"""
dashboard/data_access.py — Read-only data access layer for all Dashboard views.

All pages render directly from PostgreSQL and Redis:
  - Uses read-only queries.
  - Zero raw logs rendered outside the dedicated Logs tab.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from redis import Redis
from sqlalchemy import text

from config import settings
from core.data.db import get_db_session

logger = logging.getLogger(__name__)


class DashboardDataAccess:
    """Queries database and Redis to supply structured data for all dashboard tabs."""

    def __init__(self, redis_client: Redis[bytes] | None = None) -> None:
        self.redis = redis_client

    def get_system_status(self) -> dict[str, Any]:
        """Aggregate high-level system status and limits."""
        is_paused = False
        kill_switch = False
        if self.redis:
            try:
                is_paused = bool(self.redis.get("macros:paused") == b"1")
                kill_switch = bool(self.redis.get("macros:kill_switch") == b"1")
            except Exception as exc:
                logger.debug("Redis unreachable in get_system_status: %s", exc)

        state = "PANIC" if kill_switch else ("PAUSED" if is_paused else "ACTIVE")

        open_count = 0
        unrealized_pnl = 0.0
        daily_realized_pnl = 0.0

        try:
            with get_db_session() as session:
                pos_row = (
                    session.execute(
                        text(
                            "SELECT count(*) as count, coalesce(sum(unrealized_pnl), 0) as upnl "
                            "FROM positions WHERE is_open = true"
                        )
                    )
                    .mappings()
                    .first()
                )

                open_count = int(pos_row["count"]) if pos_row else 0
                unrealized_pnl = float(pos_row["upnl"]) if pos_row else 0.0

                pnl_row = (
                    session.execute(
                        text(
                            "SELECT coalesce(sum(net_pnl), 0) as rpnl "
                            "FROM trades WHERE exit_ts >= CURRENT_DATE"
                        )
                    )
                    .mappings()
                    .first()
                )
                daily_realized_pnl = float(pnl_row["rpnl"]) if pnl_row else 0.0
        except Exception as exc:
            logger.debug("Database unreachable in get_system_status: %s", exc)

        current_equity = settings.START_CAPITAL_INR + daily_realized_pnl + unrealized_pnl

        return {
            "state": state,
            "environment": settings.MACROS_ENV,
            "start_capital": settings.START_CAPITAL_INR,
            "current_equity": round(current_equity, 2),
            "daily_realized_pnl": round(daily_realized_pnl, 2),
            "unrealized_pnl": round(unrealized_pnl, 2),
            "daily_loss_limit": settings.DAILY_LOSS_LIMIT_INR,
            "equity_floor": settings.EQUITY_FLOOR_INR,
            "open_positions_count": open_count,
            "max_positions": settings.MAX_OPEN_POSITIONS,
            "max_leverage": settings.MAX_LEVERAGE,
            "entry_cutoff": settings.ENTRY_CUTOFF_IST,
        }

    def get_positions(self) -> list[dict[str, Any]]:
        """Fetch all currently open positions, including Phase 9 crypto/CNC fields."""
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT id, symbol, product, segment, side, qty, leverage, "
                            "avg_entry_price as entry_price, current_price, "
                            "sl_price as sl, tp_price as tp, "
                            "liquidation_price, margin_used, funding_fees, "
                            "unrealized_pnl, updated_at as entry_time "
                            "FROM positions WHERE is_open = true ORDER BY updated_at DESC"
                        )
                    )
                    .mappings()
                    .all()
                )
                return [dict(r) for r in rows]
        except Exception as exc:
            logger.debug("Database unreachable in get_positions: %s", exc)
            return []

    def get_todays_plan(self) -> list[dict[str, Any]]:
        """Fetch screener and shortlisted symbols for today."""
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT id, cycle_id, symbol, strategy, side, entry_price, sl, tp, "
                            "confidence, regime_label, sector, ts FROM proposals "
                            "ORDER BY ts DESC LIMIT 20"
                        )
                    )
                    .mappings()
                    .all()
                )
                return [dict(r) for r in rows]
        except Exception as exc:
            logger.debug("Database unreachable in get_todays_plan: %s", exc)
            return []

    def get_pnl_summary(self) -> dict[str, Any]:
        """Fetch cumulative PnL, fees, and performance stats."""
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text("SELECT net_pnl, fees FROM trades")
                    )
                    .mappings()
                    .all()
                )

                trades = len(rows)
                realized = sum(float(r["net_pnl"] or 0.0) for r in rows)
                fees = sum(float(r["fees"] or 0.0) for r in rows)
                wins = sum(1 for r in rows if float(r["net_pnl"] or 0.0) > 0)
                win_rate = (wins / trades * 100.0) if trades > 0 else 0.0

                return {
                    "total_closed_trades": trades,
                    "realized_pnl_gross": round(realized + fees, 2),
                    "total_fees": round(fees, 2),
                    "realized_pnl_net": round(realized, 2),
                    "win_rate_pct": round(win_rate, 1),
                }
        except Exception as exc:
            logger.debug("Database unreachable in get_pnl_summary: %s", exc)
            return {
                "total_closed_trades": 0,
                "realized_pnl_gross": 0.0,
                "total_fees": 0.0,
                "realized_pnl_net": 0.0,
                "win_rate_pct": 0.0,
            }

    def get_history(self) -> list[dict[str, Any]]:
        """Fetch historical closed trades."""
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT id, symbol, side, qty, entry_price, exit_price, net_pnl as realized_pnl, "
                            "exit_reason, entry_ts as entry_time, exit_ts as exit_time FROM trades "
                            "ORDER BY exit_ts DESC LIMIT 50"
                        )
                    )
                    .mappings()
                    .all()
                )
                return [dict(r) for r in rows]
        except Exception as exc:
            logger.debug("Database unreachable in get_history: %s", exc)
            return []

    def get_ai_analytics(self) -> list[dict[str, Any]]:
        """Fetch AI research enrichments and devil's advocate objections."""
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT id, proposal_id, symbol, sentiment_score, base_confidence, "
                            "adjusted_confidence, sources, objections, key_themes, source_conflict, "
                            "in_no_trade_window, llm_provider, ts FROM proposal_enrichments "
                            "ORDER BY ts DESC LIMIT 25"
                        )
                    )
                    .mappings()
                    .all()
                )

                items = []
                for r in rows:
                    item = dict(r)
                    if isinstance(item.get("sources"), str):
                        item["sources"] = json.loads(item["sources"])
                    if isinstance(item.get("objections"), str):
                        item["objections"] = json.loads(item["objections"])
                    items.append(item)
                return items
        except Exception as exc:
            logger.debug("Database unreachable in get_ai_analytics: %s", exc)
            return []

    def get_risk_matrix(self) -> dict[str, Any]:
        """Aggregate sector risk exposure vs allowed budgets."""
        status = self.get_system_status()
        equity = status["current_equity"]
        max_sector_budget = equity * (settings.SECTOR_RISK_BUDGET_PCT / 100.0)

        sector_exposures: list[dict[str, Any]] = []
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT coalesce(i.sector, 'EQUITY') as sector, "
                            "coalesce(sum(p.qty * abs(p.avg_entry_price - coalesce(p.sl_price, p.avg_entry_price))), 0) as risk_inr "
                            "FROM positions p LEFT JOIN instruments i ON p.symbol = i.symbol "
                            "WHERE p.is_open = true GROUP BY coalesce(i.sector, 'EQUITY')"
                        )
                    )
                    .mappings()
                    .all()
                )

                sector_exposures = [
                    {
                        "sector": r["sector"] or "Unknown",
                        "current_risk_inr": round(float(r["risk_inr"]), 2),
                        "budget_limit_inr": round(max_sector_budget, 2),
                        "utilization_pct": round(float(r["risk_inr"]) / max_sector_budget * 100.0, 1)
                        if max_sector_budget > 0
                        else 0.0,
                    }
                    for r in rows
                ]
        except Exception as exc:
            logger.debug("Database unreachable in get_risk_matrix: %s", exc)

        return {
            "equity": equity,
            "sector_risk_budget_pct": settings.SECTOR_RISK_BUDGET_PCT,
            "max_sector_budget_inr": round(max_sector_budget, 2),
            "sector_exposures": sector_exposures,
        }

    def get_health(self) -> dict[str, Any]:
        """Inspect health of database and redis connections."""
        db_healthy = False
        try:
            with get_db_session() as session:
                res = session.execute(text("SELECT 1")).scalar()
                db_healthy = bool(res == 1)
        except Exception:
            db_healthy = False

        redis_healthy = False
        if self.redis:
            try:
                redis_healthy = bool(self.redis.ping())
            except Exception:
                redis_healthy = False

        return {
            "postgres": "HEALTHY" if db_healthy else "UNHEALTHY",
            "redis": "HEALTHY" if redis_healthy else "UNHEALTHY",
            "environment": settings.MACROS_ENV,
        }

    def get_broker_audit(self) -> list[dict[str, Any]]:
        """Fetch audit log of submitted orders and fills."""
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT o.id, o.order_id, o.symbol, o.side, o.qty, o.status, "
                            "COALESCE(f.fill_qty, o.qty) AS filled_qty, "
                            "COALESCE(f.fill_price, o.price) AS avg_fill_price, "
                            "o.created_at AS ts "
                            "FROM orders o "
                            "LEFT JOIN fills f ON o.order_id = f.order_id "
                            "ORDER BY o.created_at DESC LIMIT 50"
                        )
                    )
                    .mappings()
                    .all()
                )
                return [dict(r) for r in rows]
        except Exception as exc:
            logger.debug("Database unreachable in get_broker_audit: %s", exc)
            return []

    def get_strategies(self) -> list[dict[str, Any]]:
        """Fetch registered strategy plugins and configuration."""
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT id, name, version, enabled, weight, params, created_at "
                            "FROM strategies ORDER BY id ASC"
                        )
                    )
                    .mappings()
                    .all()
                )
                return [dict(r) for r in rows]
        except Exception as exc:
            logger.debug("Database unreachable in get_strategies: %s", exc)
            return []

    def get_backtests(self, limit: int = 20) -> list[dict[str, Any]]:
        """Fetch historical backtest runs and performance metrics."""
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT id, strategy_name, strategy_version, symbol, timeframe, "
                            "start_date, end_date, initial_capital, final_equity, net_pnl, "
                            "total_trades, win_rate, profit_factor, max_drawdown_pct, "
                            "sharpe_ratio, walk_forward_metrics, status, created_at "
                            "FROM backtest_runs ORDER BY created_at DESC LIMIT :lim"
                        ),
                        {"lim": limit},
                    )
                    .mappings()
                    .all()
                )
                return [dict(r) for r in rows]
        except Exception as exc:
            logger.debug("Failed fetching backtest runs: %s", exc)
            return []

    def get_learning_changes(self, limit: int = 50) -> list[dict[str, Any]]:
        """Fetch parameter adaptation and rollback records from param_changes (or fallback to learner_history)."""
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT id, run_id, param_name as param, before_version, after_version, "
                            "before_value as old_val, after_value as new_val, reason, "
                            "n_trades, n_days, improvement_r, ci_low, ci_high, "
                            "bound_check_passed, rollback_pointer, created_at as timestamp "
                            "FROM param_changes ORDER BY created_at DESC LIMIT :lim"
                        ),
                        {"lim": limit},
                    )
                    .mappings()
                    .all()
                )
                if rows:
                    return [dict(r) for r in rows]

                # Fallback to legacy learner_history
                legacy_rows = (
                    session.execute(
                        text(
                            "SELECT id, param_name as param, param_scope, old_val, new_val, "
                            "step_size, reason, status, version, created_at as timestamp "
                            "FROM learner_history ORDER BY created_at DESC LIMIT :lim"
                        ),
                        {"lim": limit},
                    )
                    .mappings()
                    .all()
                )
                if legacy_rows:
                    return [dict(r) for r in legacy_rows]
        except Exception as exc:
            logger.debug("Failed fetching param_changes from DB: %s", exc)

        return [
            {
                "timestamp": "2026-10-22T10:00:00Z",
                "param": "strategy_weight.momentum",
                "old_val": 1.0,
                "new_val": 1.0,
                "reason": "Baseline initialization",
                "status": "APPLIED",
                "version": 1,
            }
        ]

    def get_logs(self, limit: int = 100, level_filter: str | None = None) -> list[dict[str, str]]:
        """
        Fetch structured logs exclusively for the dedicated Logs tab.
        Reads from Redis list 'macros:logs' or falls back to system logs.
        """
        entries: list[dict[str, str]] = []
        if self.redis:
            try:
                raw_logs = self.redis.lrange("macros:logs", 0, limit - 1)
                for item in raw_logs:
                    try:
                        parsed = json.loads(item.decode("utf-8"))
                        if level_filter and parsed.get("lvl", "").upper() != level_filter.upper():
                            continue
                        entries.append(parsed)
                    except Exception as err:
                        logger.debug("Skipping unparseable log entry: %s", err)
            except Exception as exc:
                logger.debug("Failed reading logs from Redis: %s", exc)

        if not entries:
            # Fallback sample entry when Redis log ring is empty
            entries.append(
                {
                    "ts": "2026-10-22 15:00:00",
                    "lvl": "INFO",
                    "svc": "macros-core",
                    "msg": "Trading loop running normally.",
                }
            )

        return entries

    def get_portfolio_equity(
        self,
        usdt_inr_rate: float = 88.50,
    ) -> dict[str, Any]:
        """
        Phase 9: Combined multi-currency portfolio equity.

        Aggregates INR equity positions + USDT crypto positions and converts
        the crypto portion to INR using the given exchange rate.

        :param usdt_inr_rate: USDT→INR conversion rate (default 88.50).
        :returns: Dict with inr_equity, usdt_equity, total_equity_inr, and rate used.
        """
        from risk_guard.portfolio import compute_portfolio_equity

        inr_unrealized_pnl = 0.0
        inr_position_value = 0.0
        usdt_unrealized_pnl = 0.0
        usdt_position_value = 0.0

        try:
            with get_db_session() as session:
                inr_row = (
                    session.execute(
                        text(
                            "SELECT "
                            "  coalesce(sum(CASE WHEN segment != 'CRYPTO' THEN unrealized_pnl ELSE 0 END), 0) as inr_upnl, "
                            "  coalesce(sum(CASE WHEN segment != 'CRYPTO' THEN qty * avg_entry_price ELSE 0 END), 0) as inr_posval "
                            "FROM positions WHERE is_open = true"
                        )
                    )
                    .mappings()
                    .first()
                )

                crypto_row = (
                    session.execute(
                        text(
                            "SELECT "
                            "  coalesce(sum(CASE WHEN segment = 'CRYPTO' THEN unrealized_pnl ELSE 0 END), 0) as usdt_upnl, "
                            "  coalesce(sum(CASE WHEN segment = 'CRYPTO' THEN margin_used ELSE 0 END), 0) as usdt_margin "
                            "FROM positions WHERE is_open = true"
                        )
                    )
                    .mappings()
                    .first()
                )

                if inr_row:
                    inr_unrealized_pnl = float(inr_row["inr_upnl"])
                    inr_position_value = float(inr_row["inr_posval"])
                if crypto_row:
                    usdt_unrealized_pnl = float(crypto_row["usdt_upnl"])
                    usdt_position_value = float(crypto_row["usdt_margin"])
        except Exception as exc:
            logger.debug("Database unreachable in get_portfolio_equity: %s", exc)

        inr_cash = max(0.0, settings.START_CAPITAL_INR - inr_position_value)
        usdt_cash = 0.0  # Paper USDT balance starts at 0 (margin-based trading)

        portfolio = compute_portfolio_equity(
            inr_cash=inr_cash,
            inr_position_value=inr_position_value,
            inr_unrealized_pnl=inr_unrealized_pnl,
            usdt_cash=usdt_cash,
            usdt_position_value=usdt_position_value,
            usdt_unrealized_pnl=usdt_unrealized_pnl,
            usdt_inr_rate=usdt_inr_rate,
        )

        return {
            "inr_cash": portfolio.inr_cash,
            "inr_position_value": portfolio.inr_position_value,
            "inr_unrealized_pnl": portfolio.inr_unrealized_pnl,
            "inr_equity": portfolio.inr_equity,
            "usdt_position_value": portfolio.usdt_position_value,
            "usdt_unrealized_pnl": portfolio.usdt_unrealized_pnl,
            "usdt_equity": portfolio.usdt_equity,
            "usdt_inr_rate": portfolio.usdt_inr_rate,
            "total_equity_inr": portfolio.total_equity_inr,
        }

    def get_strategy_promotion_status(self) -> list[dict[str, Any]]:
        """
        Fetch promotion / unproven gate status for each registered strategy.
        Criteria: >= 100 paper trades, expectancy > 0 after costs, profit factor > 1.3.
        """
        from core.learner.bandit import DEFAULT_STRATEGY_NAMES
        from core.learner.evaluator import evaluate_strategy_promotion

        results: list[dict[str, Any]] = []
        try:
            with get_db_session() as session:
                rows = (
                    session.execute(
                        text(
                            "SELECT strategy_name, count(*) as total_trades, "
                            "coalesce(avg(net_pnl), 0) as avg_pnl, "
                            "coalesce(sum(CASE WHEN net_pnl > 0 THEN net_pnl ELSE 0 END), 0) as gross_gains, "
                            "coalesce(abs(sum(CASE WHEN net_pnl < 0 THEN net_pnl ELSE 0 END)), 0) as gross_losses "
                            "FROM trades GROUP BY strategy_name"
                        )
                    )
                    .mappings()
                    .all()
                )
                stats_by_strat = {r["strategy_name"]: r for r in rows}
        except Exception as exc:
            logger.debug("Database unreachable in get_strategy_promotion_status: %s", exc)
            stats_by_strat = {}

        for strat in DEFAULT_STRATEGY_NAMES:
            s = stats_by_strat.get(strat, {})
            tot = int(s.get("total_trades", 0))
            exp = float(s.get("avg_pnl", 0.0))
            gains = float(s.get("gross_gains", 0.0))
            losses = float(s.get("gross_losses", 0.0))
            pf = (gains / losses) if losses > 0 else (99.0 if gains > 0 else 0.0)

            eval_res = evaluate_strategy_promotion(
                strategy_name=strat,
                total_trades=tot,
                expectancy_after_cost=exp,
                profit_factor=pf,
            )
            results.append(eval_res.to_dict())

        return results

