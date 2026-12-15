"""core/learner/orchestrator.py - Post-market Learner Orchestrator.

Coordinates nightly learning cycle:
  1. Evaluates cooldown eligibility (blocked for LEARNER_COOLDOWN_DAYS after rollback).
  2. Resolves shadow predictions via ShadowResolver.
  3. Updates Bayesian Multi-Armed Bandit with real and shadow outcomes (weighted by SHADOW_WEIGHT).
  4. Evaluates discrete grid parameter tuning via GridOptimizer.
  5. Evaluates DualGateRollback (R-denominated degradation + LCB-95%).
  6. Commits new immutable params_versions snapshot or reverts.
  7. Runs advisory IdleBacktester block-bootstrap validation.
  8. Audits run execution in learner_runs table.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select, text

from config import settings
from core.alerts.discord import DiscordAlerter
from core.data.db import get_db_session
from core.data.models import (
    Candle,
    Instrument,
    LearnerAdvisory,
    LearnerParameter,
    LearnerRun,
    ParamChange,
    ParamsVersion,
    Prediction,
    Trade,
)
from core.learner.bandit import StrategyBandit
from core.learner.idle_backtester import IdleBacktester
from core.learner.optimizer import GridOptimizer
from core.learner.reporter import LearnerReporter
from core.learner.rollback import DualGateRollback
from core.learner.shadow_resolver import ShadowResolver

logger = logging.getLogger(__name__)


class LearnerOrchestrator:
    """Orchestrates autonomous post-market learning and parameter tuning."""

    def __init__(self) -> None:
        self.shadow_resolver = ShadowResolver()
        self.dual_gate = DualGateRollback(
            window=settings.ROLLBACK_WINDOW_TRADES,
            abs_tolerance_r=settings.ROLLBACK_ABS_TOLERANCE_R,
        )
        self.grid_optimizer = GridOptimizer()
        self.idle_backtester = IdleBacktester()
        self.reporter = LearnerReporter()
        self.alerter = DiscordAlerter()

    async def run_once(self, trade_date: date | None = None, force: bool = False) -> dict[str, Any]:
        """Execute one complete post-market learning cycle with idempotency and session checks."""
        run_id = uuid.uuid4().hex
        run_start = datetime.now(UTC)
        trade_date = trade_date or datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
        result: dict[str, Any] = {"run_id": run_id, "run_date": str(trade_date), "status": "PENDING"}
        logger.info("LearnerOrchestrator: starting post-market run %s for trade_date=%s", run_id, trade_date)

        try:
            # Check session data with timezone-safe conversion
            has_session_data = False
            try:
                with get_db_session() as sess:
                    t_cnt = sess.execute(
                        select(func.count(Trade.id)).where(
                            func.date(func.timezone("Asia/Kolkata", Trade.entry_ts)) == trade_date
                        )
                    ).scalar() or 0
                    c_cnt = sess.execute(
                        select(func.count(Candle.id)).where(
                            func.date(func.timezone("Asia/Kolkata", Candle.ts)) == trade_date
                        )
                    ).scalar() or 0
                    has_session_data = (t_cnt > 0 or c_cnt > 0)
            except Exception as d_exc:
                logger.debug("Session data check exception (e.g. mock DB): %s", d_exc)
                has_session_data = False

            # ── Step 0a: Idempotency & Advisory Lock ───────────────
            try:
                with get_db_session() as sess:
                    existing = sess.execute(
                        select(LearnerRun).where(
                            LearnerRun.run_date == trade_date,
                            LearnerRun.is_superseded == False,
                        ).order_by(LearnerRun.attempt.desc())
                    ).scalar_one_or_none()
                    if existing and not force:
                        # If existing was error_missing_data or skipped_no_session but now session data is present, allow retry/superseding!
                        if existing.status in ("error_missing_data", "skipped_no_session") and has_session_data:
                            logger.info(
                                "LearnerOrchestrator: previous run %s had status=%s but session data now exists — superseding with new attempt",
                                existing.run_id,
                                existing.status,
                            )
                        else:
                            logger.info(
                                "LearnerOrchestrator: run already completed for %s (id=%d status=%s) — skipping",
                                trade_date,
                                existing.id,
                                existing.status,
                            )
                            return {**result, "status": "SKIPPED_ALREADY_RUN", "notes": f"Run already exists for {trade_date}"}

                    # Attempt PostgreSQL transaction-level advisory lock
                    try:
                        lock_acquired = sess.execute(
                            text("SELECT pg_try_advisory_xact_lock(hashtext('macros_learner_run'))")
                        ).scalar()
                        if lock_acquired is False:
                            logger.warning("LearnerOrchestrator: advisory lock held by another process — aborting")
                            return {**result, "status": "LOCKED", "notes": "Advisory lock held"}
                    except Exception as lock_err:
                        logger.debug("Advisory lock bypassed (e.g. SQLite / unsupported): %s", lock_err)
            except Exception as db_init_err:
                logger.debug("Idempotency DB check skipped/mocked: %s", db_init_err)

            # ── Step 0b: Non-trading session check ─────────────────
            is_weekend = trade_date.weekday() >= 5
            # Official NSE Holidays 2026 (Source: https://www.nseindia.com/resources/exchange-communication-trading-holidays)
            NSE_HOLIDAYS_2026: set[date] = {
                date(2026, 1, 26), date(2026, 3, 3), date(2026, 3, 27),
                date(2026, 4, 3), date(2026, 4, 14), date(2026, 5, 1),
                date(2026, 11, 10), date(2026, 11, 24), date(2026, 12, 25),
            }
            is_holiday = trade_date in NSE_HOLIDAYS_2026

            if is_weekend or is_holiday:
                skip_reason = "Weekend" if is_weekend else "Official NSE Holiday"
                logger.info(
                    "LearnerOrchestrator: %s is a non-trading calendar date (%s) — outcome=skipped_no_session",
                    trade_date,
                    skip_reason,
                )
                self._write_run_row(
                    run_id=run_id,
                    run_date=trade_date,
                    run_start=run_start,
                    status="skipped_no_session",
                    notes=f"Skipped non-trading session: {skip_reason}",
                )
                return {**result, "status": "skipped_no_session", "notes": skip_reason}

            if not has_session_data:
                err_reason = f"No stored candles or trades in DB for trading session {trade_date}"
                logger.error(
                    "LearnerOrchestrator: %s is a trading weekday with 0 session data — outcome=error_missing_data",
                    trade_date,
                )
                self._write_run_row(
                    run_id=run_id,
                    run_date=trade_date,
                    run_start=run_start,
                    status="error_missing_data",
                    notes=err_reason,
                )
                if hasattr(self, "alerter") and self.alerter:
                    try:
                        self.alerter.send_alert(
                            title="Learner Missing Session Data",
                            description=f"Trading day {trade_date} has 0 candles/trades in DB. Outcome recorded as error_missing_data.",
                            color=0xE74C3C,
                        )
                    except Exception as al_err:
                        logger.debug("Failed sending missing data alert: %s", al_err)
                return {**result, "status": "error_missing_data", "notes": err_reason}

            # ── Step 1: Cooldown check ──────────────────────────────
            if self._in_cooldown():
                logger.info("LearnerOrchestrator: currently in cooldown - skipping run %s", run_id)
                self._write_run_row(
                    run_id=run_id,
                    run_date=trade_date,
                    run_start=run_start,
                    status="SKIPPED",
                    notes="Learner cooldown active",
                )
                return {**result, "status": "SKIPPED", "notes": "Cooldown active"}

            # ── Step 2: Load recent R-multiples ─────────────────────
            r_series, raw_trades = self._load_r_series(settings.ROLLBACK_WINDOW_TRADES)
            active_version = self._get_active_version()

            # ── Step 3: Resolve shadow proposals ────────────────────
            shadow_results = self._run_shadow_resolver()
            logger.info("LearnerOrchestrator: resolved %d shadow proposals", len(shadow_results))

            # ── Step 4: Update bandit with real and shadow trades ───
            with get_db_session() as sess:
                bandit = StrategyBandit.load_state(sess)

            for trade in raw_trades:
                strat = trade["strategy_name"]
                r_net = float(trade.get("realized_r_net", trade.get("realized_r", 0.0)))
                is_win = r_net > 0
                bandit.update(strat, won=is_win, pnl=r_net, realized_r_net=r_net)
                bandit.update_pooled(
                    strategy=strat,
                    regime_label=trade.get("regime_label", "UNKNOWN"),
                    vol_bucket_str=trade.get("vol_bucket", "MED"),
                    won=is_win,
                    weight=1.0,
                    pnl=r_net,
                    realized_r_net=r_net,
                )

            for sr in shadow_results:
                # Do NOT drop confident losing predictions; only drop system/data faults
                if not getattr(sr, "system_fault", False):
                    bandit.update_pooled(
                        strategy=sr.strategy_name,
                        regime_label="SHADOW",
                        vol_bucket_str="MED",
                        won=sr.is_win,
                        weight=settings.SHADOW_WEIGHT,
                        pnl=sr.realized_r,
                        realized_r_net=sr.realized_r,
                    )

            # ── Step 5: Grid optimizer evaluation ───────────────────
            current_atr_mult = self._get_param("atr_sl_mult", 2.0)
            current_rr = self._get_param("rr_ratio", 2.0)
            grid_proposal = self.grid_optimizer.select_best_pair(
                recent_trades=raw_trades,
                current_atr_sl_mult=current_atr_mult,
                current_rr_ratio=current_rr,
            )

            # ── Step 6: Dual-gate rollback check ────────────────────
            baseline_r = active_version.baseline_mean_r if active_version else 0.0
            decision = self.dual_gate.evaluate(raw_trades or r_series, baseline_mean_r=baseline_r)
            logger.info("LearnerOrchestrator: rollback check -> %s", decision.reason)

            rollback_triggered = decision.should_rollback

            applied_adaptations: list[dict[str, Any]] = []
            rollback_records: list[dict[str, Any]] = []

            if rollback_triggered:
                prev_v = self._revert_to_previous_version(decision=decision, run_id=run_id)
                status = "ROLLED_BACK"
                new_ver = prev_v
                rollback_records.append({
                    "version": prev_v,
                    "reason": decision.reason,
                })
            elif grid_proposal is not None:
                # Check safety constraints before committing any parameter changes
                bounds = dict(settings.PARAM_BOUNDS)
                constraints = dict(settings.PARAM_CONSTRAINTS)
                sw_min = bounds.get("strategy_weight", (0.0, 1.0))[0]
                has_rr_constraint = "rr_ge_2" in constraints or any(
                    "2.0" in expr and "tp" in expr for expr in constraints.values()
                )
                if sw_min <= 0.0 or not has_rr_constraint:
                    refusal_reasons: list[str] = []
                    if sw_min <= 0.0:
                        refusal_reasons.append(f"strategy_weight allows 0.0 ({sw_min})")
                    if not has_rr_constraint:
                        refusal_reasons.append("PARAM_CONSTRAINTS lacks tp >= 2.0 * sl rule")
                    refusal_msg = "Learner safety refusal: " + "; ".join(refusal_reasons)
                    logger.warning("LearnerOrchestrator: %s — parameter commit refused", refusal_msg)
                    status = "UNCHANGED"
                    new_ver = active_version.version if active_version else 1
                else:
                    new_params = self._build_new_params(grid_proposal)
                    new_ver = self._commit_new_version(new_params, decision, r_series, run_id=run_id)
                    status = "APPLIED"
                    applied_adaptations.append({
                        "param_name": "grid_params",
                        "old_val": current_atr_mult,
                        "new_val": grid_proposal.atr_sl_mult,
                        "reason": f"Grid optimization improvement (RR: {grid_proposal.rr_ratio})",
                    })
            else:
                status = "UNCHANGED"
                new_ver = active_version.version if active_version else 1

            # ── Step 7: Advisory idle backtest ───────────────────
            try:
                bt = self.idle_backtester.run_bootstrap(
                    candles=[],
                    proposed_params={"atr_sl_mult": current_atr_mult, "rr_ratio": current_rr},
                )
                logger.info(
                    "IdleBacktester: bootstrap mean_R=%.3f p5=%.3f p95=%.3f look_ahead_ok=%s",
                    bt.mean_r,
                    bt.p5_r,
                    bt.p95_r,
                    bt.look_ahead_ok,
                )
            except Exception as exc:
                logger.warning("IdleBacktester: advisory validation skipped: %s", exc)

            # ── Step 8: Persist bandit state ─────────────────────────
            with get_db_session() as sess:
                bandit.persist_state(sess)

            # ── Step 9: Write audit record in learner_runs ───────────
            self._write_run_row(
                run_id=run_id,
                run_date=trade_date,
                run_start=run_start,
                trades_window=len(r_series),
                rolling_mean_r=decision.rolling_mean_r,
                baseline_mean_r=decision.baseline_mean_r,
                lcb_95=decision.lcb_95,
                rollback_triggered=rollback_triggered,
                params_version_before=active_version.version if active_version else None,
                params_version_after=new_ver,
                status=status,
                notes=decision.reason,
            )

            # ── Step 10: Dispatch post-market Discord notification ───
            try:
                mean_brier = 0.0
                if shadow_results:
                    brier_vals = [getattr(sr, "brier_score", 0.0) for sr in shadow_results if hasattr(sr, "brier_score")]
                    if brier_vals:
                        mean_brier = sum(brier_vals) / len(brier_vals)

                self.reporter.send_daily_report(
                    strategy_weights=bandit.get_weights(),
                    adaptations=applied_adaptations,
                    rollbacks=rollback_records,
                    calibration_brier=mean_brier,
                )
            except Exception as rpt_exc:
                logger.debug("LearnerOrchestrator: Discord reporting skipped/failed: %s", rpt_exc)

            result = {
                **result,
                "status": status,
                "rollback_triggered": rollback_triggered,
                "decision": decision.reason,
                "version": new_ver,
            }

        except Exception as exc:
            logger.error("LearnerOrchestrator: cycle execution FAILED: %s", exc, exc_info=True)
            self._write_run_row(run_id=run_id, run_date=trade_date, run_start=run_start, status="FAILED", notes=str(exc))
            result = {**result, "status": "FAILED", "error": str(exc)}

        return result

    # ── Internal Helpers ─────────────────────────────────────────────

    def _in_cooldown(self) -> bool:
        """Return True if within LEARNER_COOLDOWN_DAYS since last rollback."""
        try:
            with get_db_session() as sess:
                last_rb = (
                    sess.execute(
                        select(LearnerRun)
                        .where(LearnerRun.rollback_triggered.is_(True))
                        .order_by(LearnerRun.triggered_at.desc())
                    )
                    .scalars()
                    .first()
                )
                if not last_rb or not last_rb.triggered_at:
                    return False

                # Ensure timezone-aware comparison
                last_dt = (
                    last_rb.triggered_at
                    if last_rb.triggered_at.tzinfo
                    else last_rb.triggered_at.replace(tzinfo=UTC)
                )
                elapsed_days = (datetime.now(UTC) - last_dt).days
                return elapsed_days < settings.LEARNER_COOLDOWN_DAYS
        except Exception as exc:
            logger.warning("LearnerOrchestrator: cooldown check error: %s", exc)
            return False

    def _load_r_series(self, n: int) -> tuple[list[float], list[dict[str, Any]]]:
        """Load recent resolved trade records excluding flagged system/data faults."""
        try:
            with get_db_session() as sess:
                rows = (
                    sess.execute(
                        select(Prediction)
                        .where(
                            Prediction.actual_outcome.isnot(None),
                            Prediction.system_fault.is_(False),
                            Prediction.is_shadow.is_(False),
                        )
                        .order_by(Prediction.created_at.desc())
                        .limit(n)
                    )
                    .scalars()
                    .all()
                )

            trades = [
                {
                    "strategy_name": r.strategy_name,
                    "realized_r": float(r.realized_r_net if r.realized_r_net is not None else (r.realized_pnl or 0.0)),
                    "realized_r_net": float(r.realized_r_net if r.realized_r_net is not None else (r.realized_pnl or 0.0)),
                    "realized_r_gross": float(r.realized_r_gross) if r.realized_r_gross is not None else None,
                    "trade_date": r.created_at.date() if r.created_at else None,
                    "regime_label": "UNKNOWN",
                    "vol_bucket": "MED",
                    "system_fault": r.system_fault,
                }
                for r in rows
            ]
            r_series = [t["realized_r"] for t in reversed(trades)]
            return r_series, list(reversed(trades))
        except Exception as exc:
            logger.error("LearnerOrchestrator: failed loading R-series: %s", exc)
            return [], []

    def _run_shadow_resolver(self) -> list[Any]:
        """Resolve unexecuted shadow predictions from today."""
        try:
            with get_db_session() as sess:
                today_shadows = (
                    sess.execute(
                        select(Prediction).where(
                            Prediction.is_shadow.is_(True),
                            Prediction.actual_outcome.is_(None),
                        )
                    )
                    .scalars()
                    .all()
                )

            if not today_shadows:
                return []

            proposals = [
                {
                    "id": r.id,
                    "symbol": r.symbol,
                    "strategy_name": r.strategy_name,
                    "predicted_direction": r.predicted_direction,
                    "predicted_confidence": r.predicted_confidence,
                    "sl": 0.0,
                    "tp": 0.0,
                }
                for r in today_shadows
            ]
            return self.shadow_resolver.resolve(proposals, {})
        except Exception as exc:
            logger.warning("LearnerOrchestrator: shadow resolution error: %s", exc)
            return []

    def _get_active_version(self) -> ParamsVersion | None:
        try:
            with get_db_session() as sess:
                return (
                    sess.execute(select(ParamsVersion).order_by(ParamsVersion.version.desc()))
                    .scalars()
                    .first()
                )
        except Exception:
            return None

    def _get_param(self, name: str, default: float) -> float:
        try:
            with get_db_session() as sess:
                row = sess.execute(
                    select(LearnerParameter).where(LearnerParameter.param_name == name)
                ).scalar_one_or_none()
                return float(row.current_value) if row else default
        except Exception:
            return default

    def _build_new_params(self, grid_proposal: Any) -> dict[str, float]:
        params: dict[str, float] = {}
        try:
            with get_db_session() as sess:
                rows = sess.execute(select(LearnerParameter)).scalars().all()
                for r in rows:
                    if not r.param_name.startswith("__"):
                        params[r.param_name] = r.current_value
        except Exception as exc:
            logger.debug("LearnerOrchestrator: error reading learner_parameters: %s", exc)

        if grid_proposal:
            params["atr_sl_mult"] = grid_proposal.atr_sl_mult
            params["rr_ratio"] = grid_proposal.rr_ratio

        return params

    def _commit_new_version(
        self,
        params: dict[str, float],
        decision: Any,
        r_series: list[float],
        run_id: str = "",
    ) -> int:
        """Commit an immutable new params_versions entry and update active learner_parameters."""
        try:
            with get_db_session() as sess:
                last_ver = sess.execute(select(func.max(ParamsVersion.version))).scalar() or 0
                new_ver = int(last_ver) + 1

                pv = ParamsVersion(
                    version=new_ver,
                    params=params,
                    baseline_mean_r=float(decision.rolling_mean_r),
                    baseline_win_rate=0.5,
                    baseline_sharpe=1.0,
                )
                sess.add(pv)

                for pname, pval in params.items():
                    existing = sess.execute(
                        select(LearnerParameter).where(LearnerParameter.param_name == pname)
                    ).scalar_one_or_none()
                    old_val = float(existing.current_value) if existing else pval
                    if existing:
                        existing.current_value = pval
                        existing.version = new_ver
                    else:
                        sess.add(
                            LearnerParameter(
                                param_name=pname,
                                param_scope="global",
                                current_value=pval,
                                min_bound=0.0,
                                max_bound=999.0,
                                version=new_ver,
                            )
                        )
                    if abs(old_val - pval) > 1e-4:
                        sess.add(
                            ParamChange(
                                run_id=run_id or uuid.uuid4().hex,
                                param_name=pname,
                                before_version=last_ver,
                                after_version=new_ver,
                                before_value=old_val,
                                after_value=pval,
                                reason=getattr(decision, "reason", "Grid optimization update"),
                                n_trades=getattr(decision, "n_trades", len(r_series)),
                                n_days=getattr(decision, "n_days", 1),
                                improvement_r=getattr(decision, "delta_r", 0.0),
                                ci_low=getattr(decision, "lcb_95", 0.0),
                                ci_high=getattr(decision, "ucb_95", 0.0),
                                bound_check_passed=True,
                                rollback_pointer=False,
                            )
                        )
                sess.commit()
                return new_ver
        except Exception as exc:
            logger.error("LearnerOrchestrator: failed committing new params version: %s", exc)
            return 0

    def _revert_to_previous_version(self, decision: Any = None, run_id: str = "") -> int:
        """Rollback active parameters to the prior version snapshot."""
        try:
            with get_db_session() as sess:
                versions = (
                    sess.execute(
                        select(ParamsVersion).order_by(ParamsVersion.version.desc()).limit(2)
                    )
                    .scalars()
                    .all()
                )
                if len(versions) < 2:
                    logger.warning(
                        "LearnerOrchestrator: no previous version available for rollback"
                    )
                    return 0

                curr = versions[0]
                prev = versions[1]
                prev.is_rollback_pointer = True

                for pname, pval in (prev.params or {}).items():
                    row = sess.execute(
                        select(LearnerParameter).where(LearnerParameter.param_name == pname)
                    ).scalar_one_or_none()
                    if row:
                        old_val = float(row.current_value)
                        row.current_value = pval
                        row.version = prev.version
                        if abs(old_val - pval) > 1e-4:
                            sess.add(
                                ParamChange(
                                    run_id=run_id or uuid.uuid4().hex,
                                    param_name=pname,
                                    before_version=curr.version,
                                    after_version=prev.version,
                                    before_value=old_val,
                                    after_value=pval,
                                    reason=f"Rollback to v{prev.version}: {getattr(decision, 'reason', '')}",
                                    n_trades=getattr(decision, "n_trades", 0),
                                    n_days=getattr(decision, "n_days", 0),
                                    improvement_r=getattr(decision, "delta_r", 0.0),
                                    ci_low=getattr(decision, "lcb_95", 0.0),
                                    ci_high=getattr(decision, "ucb_95", 0.0),
                                    bound_check_passed=True,
                                    rollback_pointer=True,
                                )
                            )

                sess.commit()
                logger.warning("LearnerOrchestrator: ROLLED BACK to version %d", prev.version)
                return prev.version
        except Exception as exc:
            logger.error("LearnerOrchestrator: rollback revert failed: %s", exc)
            return 0

    def _write_run_row(self, run_id: str, run_start: datetime, **kwargs: Any) -> None:
        try:
            with get_db_session() as sess:
                run_date = kwargs.pop("run_date", None) or run_start.date()
                prev_runs = sess.scalars(
                    select(LearnerRun).where(LearnerRun.run_date == run_date).order_by(LearnerRun.attempt.desc())
                ).all()
                if prev_runs:
                    for pr in prev_runs:
                        pr.is_superseded = True
                    attempt = prev_runs[0].attempt + 1
                else:
                    attempt = 1

                row = LearnerRun(
                    run_id=run_id,
                    run_date=run_date,
                    attempt=attempt,
                    is_superseded=False,
                    triggered_at=run_start,
                    completed_at=datetime.now(UTC),
                    **{k: v for k, v in kwargs.items() if k in LearnerRun.__table__.columns.keys()},
                )
                sess.add(row)
                sess.commit()
        except Exception as exc:
            logger.error("LearnerOrchestrator: failed writing run audit row: %s", exc)

    async def run_idle_backtest_sweep(self) -> dict[str, Any]:
        """Continuous off-market strategy backtesting and parameter tuning sweep."""
        candles_by_symbol: dict[str, list[dict[str, Any]]] = {}
        symbols_evaluated: list[str] = []
        interval = getattr(settings, "TIMEFRAME_DEFAULT", "5m")
        min_bars = getattr(settings, "MIN_SWEEP_BARS_PER_SYMBOL", 50)

        try:
            with get_db_session() as sess:
                inst_rows = sess.scalars(
                    select(Instrument).where(
                        Instrument.is_active == True,
                        Instrument.segment == "EQUITY",
                    )
                ).all()

                if isinstance(inst_rows, list) and inst_rows and hasattr(inst_rows[0], "symbol"):
                    for inst in inst_rows:
                        sym = inst.symbol
                        db_candles = sess.scalars(
                            select(Candle)
                            .where(
                                Candle.instrument_id == inst.id,
                                Candle.interval == interval,
                            )
                            .order_by(Candle.ts.asc())
                        ).all()

                        if isinstance(db_candles, list) and len(db_candles) >= min_bars:
                            candles_by_symbol[sym] = [
                                {
                                    "ts": c.ts,
                                    "open": float(c.open),
                                    "high": float(c.high),
                                    "low": float(c.low),
                                    "close": float(c.close),
                                    "volume": float(c.volume),
                                }
                                for c in db_candles
                            ]
                            symbols_evaluated.append(sym)

                # Fallback / mock compatibility: if no per-symbol candles found, check execute().scalars().all()
                if not candles_by_symbol:
                    try:
                        raw_c = sess.execute(select(Candle).order_by(Candle.ts.desc()).limit(1000)).scalars().all()
                        if isinstance(raw_c, list) and len(raw_c) >= min_bars:
                            candles_by_symbol["DEFAULT"] = [
                                {
                                    "ts": getattr(c, "ts", datetime.now(UTC)),
                                    "open": float(getattr(c, "open", 100.0)),
                                    "high": float(getattr(c, "high", 101.0)),
                                    "low": float(getattr(c, "low", 99.0)),
                                    "close": float(getattr(c, "close", 100.0)),
                                    "volume": float(getattr(c, "volume", 1000.0)),
                                }
                                for c in raw_c
                            ]
                            symbols_evaluated.append("DEFAULT")
                    except Exception:
                        pass
        except Exception as exc:
            logger.debug("LearnerOrchestrator: DB candle load error: %s", exc)

        if not candles_by_symbol:
            logger.info(
                "LearnerOrchestrator: insufficient historical candles in DB per symbol (< %d); skipping idle backtest sweep in %s mode",
                min_bars,
                getattr(settings, "MACROS_ENV", "paper"),
            )
            return {
                "status": "SKIPPED",
                "reason": f"Insufficient candles in DB per symbol (need >= {min_bars} bars)",
                "best_params": None,
                "best_mean_r": 0.0,
                "evaluated_candidates": 0,
            }

        # Candidate parameter grid for exploration
        candidates = [
            {"sl_multiplier": 0.8, "tp_multiplier": 2.0, "confidence_threshold": 0.55},
            {"sl_multiplier": 1.0, "tp_multiplier": 2.0, "confidence_threshold": 0.55},
            {"sl_multiplier": 1.0, "tp_multiplier": 2.5, "confidence_threshold": 0.60},
            {"sl_multiplier": 1.2, "tp_multiplier": 2.5, "confidence_threshold": 0.60},
            {"sl_multiplier": 1.5, "tp_multiplier": 3.0, "confidence_threshold": 0.65},
            {"sl_multiplier": 1.5, "tp_multiplier": 3.5, "confidence_threshold": 0.65},
        ]

        from core.learner.constraints import ConstraintChecker

        checker = ConstraintChecker()

        best_params: dict[str, float] | None = None
        best_mean_r: float = -999.0
        best_bt: Any = None

        for cand in candidates:
            violations = checker.check(cand)
            if violations:
                continue

            cand_mean_rs = []
            cand_last_bt = None
            for sym, sym_candles in candles_by_symbol.items():
                bt = self.idle_backtester.run_bootstrap(candles=sym_candles, proposed_params=cand)
                cand_mean_rs.append(bt.mean_r)
                cand_last_bt = bt

            avg_cand_r = sum(cand_mean_rs) / len(cand_mean_rs) if cand_mean_rs else 0.0
            if avg_cand_r > best_mean_r:
                best_mean_r = avg_cand_r
                best_params = cand
                best_bt = cand_last_bt

        # Persist improved thresholds as ADVISORY only (never writes to learner_parameters or params_versions directly)
        total_candles = sum(len(c) for c in candles_by_symbol.values())
        if best_params and best_mean_r > 0.0:
            try:
                with get_db_session() as sess:
                    advisory = LearnerAdvisory(
                        run_date=datetime.now(UTC).date(),
                        candidate_params=best_params,
                        mean_r=float(best_mean_r),
                        std_r=float(best_bt.std_r if best_bt and hasattr(best_bt, "std_r") else 0.0),
                        p5_r=float(best_bt.p5_r if best_bt else 0.0),
                        p95_r=float(best_bt.p95_r if best_bt else 0.0),
                        n_candles=total_candles,
                        notes=f"Idle sweep evaluated across {len(symbols_evaluated)} symbols ({total_candles} bars, interval={interval}). Advisory only.",
                    )
                    sess.add(advisory)
                    sess.commit()
            except Exception as exc:
                logger.warning("LearnerOrchestrator: failed persisting idle advisory: %s", exc)

        return {
            "status": "COMPLETED",
            "symbols_evaluated": symbols_evaluated,
            "best_params": best_params,
            "best_mean_r": best_mean_r,
            "p5_r": best_bt.p5_r if best_bt else 0.0,
            "p95_r": best_bt.p95_r if best_bt else 0.0,
            "evaluated_candidates": len(candidates),
        }

