"""
core/learner/service.py — Learner service orchestrator for bandit, calibration, optimizer & rollback.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from core.data.db import get_db_session
from core.data.models import LearnerHistory, LearnerParameter, Prediction
from core.learner.bandit import StrategyBandit
from core.learner.calibration import ConfidenceCalibrator
from core.learner.optimizer import BoundedOptimizer, ProposedAdjustment
from core.learner.reporter import LearnerReporter
from core.learner.rollback import RollbackEvent, RollbackManager

logger = logging.getLogger(__name__)


class LearnerService:
    """
    Central coordinator for online parameter tuning, confidence calibration, and rollback safety.
    """

    def __init__(
        self,
        bandit: StrategyBandit | None = None,
        calibrator: ConfidenceCalibrator | None = None,
        optimizer: BoundedOptimizer | None = None,
        rollback_mgr: RollbackManager | None = None,
        reporter: LearnerReporter | None = None,
    ) -> None:
        self.bandit = bandit or StrategyBandit()
        self.calibrator = calibrator or ConfidenceCalibrator()
        self.optimizer = optimizer or BoundedOptimizer()
        self.rollback_mgr = rollback_mgr or RollbackManager()
        self.reporter = reporter or LearnerReporter()

        # Cache of in-memory active parameters
        self._active_params: dict[str, float] = {}
        self._db_hydrated: bool = False
        self._init_active_params()

    def _init_active_params(self) -> None:
        """Initialize active parameters from DB or defaults."""
        self._db_hydrated = False
        try:
            with get_db_session() as session:
                rows = session.execute(select(LearnerParameter)).scalars().all()
                for r in rows:
                    if r.param_name.startswith("__"):
                        continue
                    key = f"{r.param_scope}.{r.param_name}" if r.param_scope != "global" else r.param_name
                    self._active_params[key] = r.current_value
                if rows:
                    self._db_hydrated = True
                    logger.info("LearnerService: loaded %d parameters from DB", len(self._active_params))
        except Exception as exc:
            logger.error("LearnerService: FAILED reading initial learner parameters from DB (using defaults): %s", exc)

    def get_active_version(self) -> int | None:
        """Fetch latest active version from params_versions ledger."""
        from core.data.models import ParamsVersion
        try:
            with get_db_session() as session:
                row = session.execute(
                    select(ParamsVersion).order_by(ParamsVersion.version.desc())
                ).scalars().first()
                return row.version if row else None
        except Exception as exc:
            logger.warning("LearnerService: could not query active params version: %s", exc)
            return None

        # Baseline defaults
        defaults = {
            "sizing_multiplier": 1.0,
            "confidence_threshold": 0.60,
            "tp_multiplier": 2.0,
            "sl_multiplier": 1.0,
        }
        for k, v in defaults.items():
            if k not in self._active_params:
                self._active_params[k] = v

        # Seed initial snapshot if empty
        if not self.rollback_mgr.snapshots:
            self.rollback_mgr.create_snapshot(
                parameters=self._active_params,
                baseline_win_rate=0.50,
                baseline_sharpe=1.0,
                baseline_dd_pct=5.0,
            )

    def record_prediction(
        self,
        cycle_id: str,
        symbol: str,
        strategy_name: str,
        predicted_confidence: float,
        predicted_direction: str,
    ) -> int:
        """Record trade proposal prediction in DB."""
        try:
            with get_db_session() as session:
                pred = Prediction(
                    cycle_id=cycle_id,
                    symbol=symbol,
                    strategy_name=strategy_name,
                    predicted_confidence=predicted_confidence,
                    predicted_direction=predicted_direction,
                )
                session.add(pred)
                session.commit()
                return pred.id
        except Exception as exc:
            logger.error("Failed persisting prediction: %s", exc)
            return 0

    def resolve_prediction(
        self,
        prediction_id: int,
        realized_pnl: float,
        outcome: str = "WIN",
    ) -> None:
        """Pair prediction with actual trade outcome and update bandit & calibrator."""
        won = (outcome.upper() == "WIN" or realized_pnl > 0)
        try:
            with get_db_session() as session:
                pred = session.get(Prediction, prediction_id)
                if pred:
                    pred.actual_outcome = "WIN" if won else "LOSS"
                    pred.realized_pnl = realized_pnl
                    pred.resolved_at = datetime.now(UTC)
                    pred.brier_score = self.calibrator.brier_score(
                        [pred.predicted_confidence], [1 if won else 0]
                    )
                    strategy = pred.strategy_name
                    session.commit()

                    # Update bandit prior
                    self.bandit.update(strategy, won=won, pnl=realized_pnl)
        except Exception as exc:
            logger.error("Failed resolving prediction %d: %s", prediction_id, exc)

    def tune_and_adapt(
        self,
        recent_win_rate: float,
        recent_sharpe: float,
        recent_dd_pct: float,
        recent_profit_factor: float = 1.0,
        recent_avg_pnl: float = 0.0,
    ) -> dict[str, Any]:
        """
        Execute self-tuning cycle with degradation check and bounded adaptation.
        """
        # 1. Check for degradation against snapshot baseline
        rb_event: RollbackEvent = self.rollback_mgr.check_and_rollback(
            current_parameters=self._active_params,
            post_win_rate=recent_win_rate,
            post_sharpe=recent_sharpe,
            post_dd_pct=recent_dd_pct,
        )

        if rb_event.triggered:
            # Revert in-memory parameters and persist rollback in DB
            self._active_params = dict(rb_event.reverted_parameters)
            self._record_history_entries(
                adjustments=[
                    ProposedAdjustment(
                        param_name=k,
                        param_scope="global",
                        old_value=0.0,
                        new_value=v,
                        step_size=0.0,
                        reason=f"Rollback to v{rb_event.version_reverted_to}: {rb_event.reason}",
                        is_clamped=False,
                        is_valid=True,
                    )
                    for k, v in self._active_params.items()
                ],
                status="ROLLED_BACK",
                version=rb_event.version_reverted_to,
            )
            return {
                "status": "ROLLED_BACK",
                "version": rb_event.version_reverted_to,
                "reason": rb_event.reason,
                "active_parameters": self._active_params,
            }

        # 2. Compute bounded parameter updates via optimizer
        applied_adjustments: list[ProposedAdjustment] = []

        # Tune global multipliers
        for param in ("sizing_multiplier", "tp_multiplier", "sl_multiplier"):
            curr_val = self._active_params.get(param, 1.0)
            direction = 1.0 if (recent_win_rate > 0.55 and recent_profit_factor > 1.2) else (-1.0 if recent_win_rate < 0.40 else 0.0)
            if direction != 0.0:
                adj = self.optimizer.compute_step(
                    param_name=param,
                    current_value=curr_val,
                    gradient_or_direction=direction,
                    scope="global",
                    reason=f"WinRate={recent_win_rate:.2f}, PF={recent_profit_factor:.2f}",
                )
                self._active_params[param] = adj.new_value
                applied_adjustments.append(adj)

        # 3. Create new snapshot and persist history if adjustments were made
        new_version = self.rollback_mgr.active_version
        if applied_adjustments:
            new_snap = self.rollback_mgr.create_snapshot(
                parameters=self._active_params,
                baseline_win_rate=recent_win_rate,
                baseline_sharpe=recent_sharpe,
                baseline_dd_pct=recent_dd_pct,
            )
            new_version = new_snap.version
            self._record_history_entries(applied_adjustments, status="APPLIED", version=new_version)

        return {
            "status": "APPLIED" if applied_adjustments else "UNCHANGED",
            "version": new_version,
            "adjustments": [
                {"param": a.param_name, "old": a.old_value, "new": a.new_value, "reason": a.reason}
                for a in applied_adjustments
            ],
            "active_parameters": self._active_params,
        }

    def _record_history_entries(
        self,
        adjustments: list[ProposedAdjustment],
        status: str = "APPLIED",
        version: int = 1,
    ) -> None:
        """Persist parameter adjustments to PostgreSQL after validating constraints."""
        from config import settings
        from core.learner.constraints import ConstraintChecker

        checker = ConstraintChecker(settings.PARAM_CONSTRAINTS)
        violations = checker.check(self._active_params)
        if violations:
            logger.error("LearnerService: constraint violations BLOCKED write: %s", violations)
            return

        try:
            with get_db_session() as session:
                for adj in adjustments:
                    # Update or insert into learner_parameters
                    p_row = session.execute(
                        select(LearnerParameter).where(
                            LearnerParameter.param_name == adj.param_name,
                            LearnerParameter.param_scope == adj.param_scope,
                        )
                    ).scalar_one_or_none()

                    lo, hi = self.optimizer.get_bounds(adj.param_name)
                    if p_row:
                        p_row.current_value = adj.new_value
                        p_row.version = version
                        p_row.updated_at = datetime.now(UTC)
                    else:
                        p_row = LearnerParameter(
                            param_name=adj.param_name,
                            param_scope=adj.param_scope,
                            current_value=adj.new_value,
                            min_bound=lo,
                            max_bound=hi,
                            version=version,
                        )
                        session.add(p_row)

                    # Append to learner_history
                    hist = LearnerHistory(
                        param_name=adj.param_name,
                        param_scope=adj.param_scope,
                        old_val=adj.old_value,
                        new_val=adj.new_value,
                        step_size=adj.step_size,
                        reason=adj.reason,
                        status=status,
                        version=version,
                    )
                    session.add(hist)

                session.commit()
        except Exception as exc:
            logger.error("Failed recording learner history: %s", exc)
