"""
core/backtest/runner.py — Backtest execution orchestrator and database persistence.

Runs backtests on one or more strategies over historical/synthetic 5m candles,
executes walk-forward validation, and writes results to PostgreSQL.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any
import uuid

import numpy as np
from sqlalchemy import text

from core.backtest.engine import BacktestEngine
from core.backtest.metrics import BacktestMetrics
from core.backtest.registry import strategy_registry
from core.backtest.walk_forward import WalkForwardAnalyzer, WalkForwardSummary
from core.data.db import get_db_session
from core.strategies.base import BaseStrategy

logger = logging.getLogger(__name__)


def generate_backtest_candles(
    symbol: str,
    days: int = 22,  # ~1 month of trading days
    base_price: float | None = None,
    seed: int | None = None,
) -> list[dict[str, Any]]:
    """
    Generate ~1 month of realistic 5-minute candles (75 bars/day, 09:15–15:30 IST).
    Uses deterministic seeding for reproducibility.
    """
    base_prices = {
        "RELIANCE": 1280.0,
        "TCS": 3950.0,
        "INFY": 1820.0,
        "HDFCBANK": 1720.0,
    }
    current_price = base_price or base_prices.get(symbol, 1000.0)
    effective_seed = seed if seed is not None else (hash(symbol) % (2**32 - 1))
    rng = np.random.default_rng(effective_seed)

    # Generate up to today
    end_date = datetime.now(timezone.utc).replace(hour=15, minute=30, second=0, microsecond=0)
    start_date = end_date - timedelta(days=int(days * 1.5))

    candles: list[dict[str, Any]] = []
    curr = start_date
    trading_days_counted = 0

    while curr <= end_date and trading_days_counted < days:
        if curr.weekday() < 5:  # Monday to Friday
            trading_days_counted += 1
            # Daily regime personality: 35% Bullish Trend, 30% Bearish Trend, 35% Range
            day_type = rng.choice(["BULLISH", "BEARISH", "RANGE"], p=[0.35, 0.30, 0.35])
            day_drift = 0.00025 if day_type == "BULLISH" else (-0.00025 if day_type == "BEARISH" else 0.0)
            prev_move = 0.0

            # 1-2 intraday burst periods (e.g. morning breakout or afternoon drive)
            burst_start = int(rng.integers(10, 45))
            burst_len = int(rng.integers(6, 14))
            burst_end = burst_start + burst_len

            for bar in range(75):
                bar_minute = 15 + bar * 5
                bar_hour = 9 + (bar_minute // 60)
                bar_min = bar_minute % 60
                ts = curr.replace(hour=bar_hour, minute=bar_min, second=0, microsecond=0)

                # Intraday momentum autocorrelation with regime drift
                is_burst = burst_start <= bar <= burst_end and day_type != "RANGE"
                burst_mult = 1.8 if is_burst else 1.0

                noise = float(rng.normal(0.0, 0.0015))
                pct_move = (0.22 * prev_move) + (day_drift * burst_mult) + (noise * (1.2 if is_burst else 0.85))
                prev_move = pct_move

                open_p = round(current_price, 2)
                close_p = max(1.0, round(open_p * (1.0 + pct_move), 2))
                high_noise = abs(float(rng.normal(0, 0.0012 * open_p)))
                low_noise = abs(float(rng.normal(0, 0.0012 * open_p)))
                high_p = max(open_p, close_p) + round(high_noise, 2)
                low_p = min(open_p, close_p) - round(low_noise, 2)

                # Realistic volume model: surges during bursts and open/close sessions
                base_vol = 4500.0
                vol_factor = 2.4 if is_burst else (1.5 if bar < 12 or bar > 65 else 1.0)
                volume = max(100.0, round(float(rng.exponential(base_vol * vol_factor)), 0))

                current_price = close_p
                candles.append(
                    {
                        "ts": ts,
                        "open": open_p,
                        "high": high_p,
                        "low": low_p,
                        "close": close_p,
                        "volume": volume,
                    }
                )
        curr += timedelta(days=1)

    return candles


class BacktestRunner:
    """Orchestrates backtests, walk-forward validation, and persistence."""

    def __init__(self, initial_capital: float = 100000.0, slippage_pct: float = 0.0005) -> None:
        self.initial_capital = initial_capital
        self.slippage_pct = slippage_pct

    def run_strategy(
        self,
        strategy: BaseStrategy | str,
        symbol: str = "RELIANCE",
        candles: list[dict[str, Any]] | None = None,
        run_walk_forward: bool = True,
        save_to_db: bool = True,
    ) -> dict[str, Any]:
        """
        Run a single strategy backtest.
        """
        strat_obj: BaseStrategy = (
            strategy_registry.get(strategy) if isinstance(strategy, str) else strategy
        )
        data = candles if candles is not None else generate_backtest_candles(symbol)
        if not data:
            raise ValueError(f"No candle data available to backtest {strat_obj.name} on {symbol}")

        engine = BacktestEngine(
            strategy=strat_obj,
            initial_capital=self.initial_capital,
            slippage_pct=self.slippage_pct,
        )
        metrics: BacktestMetrics = engine.run(symbol, data)

        wf_summary: WalkForwardSummary | None = None
        if run_walk_forward:
            wf_analyzer = WalkForwardAnalyzer(
                strategy=strat_obj,
                initial_capital=self.initial_capital,
                slippage_pct=self.slippage_pct,
            )
            wf_summary = wf_analyzer.analyze(symbol, data)

        run_id = str(uuid.uuid4())
        start_ts = data[0]["ts"]
        end_ts = data[-1]["ts"]

        run_record = {
            "id": run_id,
            "strategy_name": strat_obj.name,
            "strategy_version": getattr(strat_obj, "version", "1.0.0"),
            "symbol": symbol,
            "timeframe": "5m",
            "start_date": start_ts,
            "end_date": end_ts,
            "initial_capital": self.initial_capital,
            "final_equity": metrics.final_equity,
            "net_pnl": metrics.net_pnl,
            "total_trades": metrics.total_trades,
            "win_rate": metrics.win_rate,
            "profit_factor": metrics.profit_factor,
            "max_drawdown_pct": metrics.max_drawdown_pct,
            "sharpe_ratio": metrics.sharpe_ratio,
            "metrics": metrics.to_dict(),
            "walk_forward_metrics": wf_summary.to_dict() if wf_summary else None,
            "params": {"slippage_pct": self.slippage_pct},
            "status": "COMPLETED",
        }

        if save_to_db:
            self._save_to_db(run_record, metrics)

        return run_record

    def run_all_builtins(
        self,
        symbol: str = "RELIANCE",
        candles: list[dict[str, Any]] | None = None,
        save_to_db: bool = True,
    ) -> list[dict[str, Any]]:
        """
        Backtest all registered strategies (momentum, mean_reversion, breakout).
        """
        data = candles if candles is not None else generate_backtest_candles(symbol)
        results: list[dict[str, Any]] = []
        for strat in strategy_registry.get_all_builtins():
            res = self.run_strategy(
                strategy=strat,
                symbol=symbol,
                candles=data,
                run_walk_forward=True,
                save_to_db=save_to_db,
            )
            results.append(res)
        return results

    def _save_to_db(self, run_record: dict[str, Any], metrics: BacktestMetrics) -> None:
        """Write backtest run and associated trade records to PostgreSQL."""
        try:
            import json
            from core.data.models import BacktestRun, BacktestTrade

            with get_db_session() as session:
                run_entity = BacktestRun(
                    id=run_record["id"],
                    strategy_name=run_record["strategy_name"],
                    strategy_version=run_record["strategy_version"],
                    symbol=run_record["symbol"],
                    timeframe=run_record["timeframe"],
                    start_date=run_record["start_date"],
                    end_date=run_record["end_date"],
                    initial_capital=run_record["initial_capital"],
                    final_equity=run_record["final_equity"],
                    net_pnl=run_record["net_pnl"],
                    total_trades=run_record["total_trades"],
                    win_rate=run_record["win_rate"],
                    profit_factor=run_record["profit_factor"],
                    max_drawdown_pct=run_record["max_drawdown_pct"],
                    sharpe_ratio=run_record["sharpe_ratio"],
                    metrics=run_record["metrics"],
                    walk_forward_metrics=run_record["walk_forward_metrics"],
                    params=run_record["params"],
                    status=run_record["status"],
                )
                session.add(run_entity)

                # Save top trades (up to 100)
                for t in metrics.trades[:100]:
                    trade_entity = BacktestTrade(
                        run_id=run_record["id"],
                        symbol=t.symbol,
                        strategy_name=t.strategy_name,
                        side=t.side,
                        entry_time=t.entry_time,
                        exit_time=t.exit_time,
                        entry_price=t.entry_price,
                        exit_price=t.exit_price,
                        qty=t.qty,
                        gross_pnl=t.gross_pnl,
                        fees=t.fees,
                        net_pnl=t.net_pnl,
                        exit_reason=t.exit_reason,
                    )
                    session.add(trade_entity)

                session.commit()
                logger.info("Persisted backtest run %s for %s", run_record["id"], run_record["strategy_name"])
        except Exception as exc:
            logger.error("Failed to persist backtest run to DB: %s", exc, exc_info=True)
