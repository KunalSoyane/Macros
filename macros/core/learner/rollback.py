"""
core/learner/rollback.py — Parameter snapshot manager and automated degradation rollback.

Monitors post-tuning performance over a validation window and rolls back parameters
if degradation is detected (win rate drop > 15%, Sharpe drop > 20%, or drawdown increase).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

logger = logging.getLogger(__name__)


@dataclass
class ParameterSnapshot:
    version: int
    parameters: dict[str, float]
    baseline_win_rate: float
    baseline_sharpe: float
    baseline_dd_pct: float
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass
class RollbackEvent:
    triggered: bool
    version_reverted_to: int
    reason: str
    reverted_parameters: dict[str, float]
    degradation_metrics: dict[str, float]
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


class RollbackManager:
    """
    Tracks parameter versions and automatically triggers rollback upon performance degradation.
    """

    def __init__(
        self,
        win_rate_drop_threshold: float = 0.15,  # 15% drop
        sharpe_drop_threshold: float = 0.20,    # 20% drop
        max_dd_increase_threshold: float = 0.10, # 10% DD surge
    ) -> None:
        self.win_rate_drop_threshold = win_rate_drop_threshold
        self.sharpe_drop_threshold = sharpe_drop_threshold
        self.max_dd_increase_threshold = max_dd_increase_threshold

        self.snapshots: list[ParameterSnapshot] = []
        self.active_version: int = 1

    def create_snapshot(
        self,
        parameters: dict[str, float],
        baseline_win_rate: float,
        baseline_sharpe: float,
        baseline_dd_pct: float,
    ) -> ParameterSnapshot:
        """Save a new versioned parameter snapshot."""
        new_version = (self.snapshots[-1].version + 1) if self.snapshots else 1
        snap = ParameterSnapshot(
            version=new_version,
            parameters=dict(parameters),
            baseline_win_rate=baseline_win_rate,
            baseline_sharpe=baseline_sharpe,
            baseline_dd_pct=baseline_dd_pct,
        )
        self.snapshots.append(snap)
        self.active_version = new_version
        logger.info("Saved parameter snapshot version %d: %s", new_version, parameters)
        return snap

    def check_and_rollback(
        self,
        current_parameters: dict[str, float],
        post_win_rate: float,
        post_sharpe: float,
        post_dd_pct: float,
    ) -> RollbackEvent:
        """
        Evaluate post-change metrics against active baseline.
        If degradation is detected, revert to previous snapshot.
        """
        if len(self.snapshots) < 2:
            return RollbackEvent(
                triggered=False,
                version_reverted_to=self.active_version,
                reason="No previous snapshot available for rollback",
                reverted_parameters=current_parameters,
                degradation_metrics={},
            )

        active_snap = self.snapshots[-1]
        prev_snap = self.snapshots[-2]

        # Calculate degradation deltas
        wr_drop = active_snap.baseline_win_rate - post_win_rate
        sharpe_drop = (
            (active_snap.baseline_sharpe - post_sharpe) / max(0.1, abs(active_snap.baseline_sharpe))
            if active_snap.baseline_sharpe > 0
            else 0.0
        )
        dd_increase = post_dd_pct - active_snap.baseline_dd_pct

        reasons = []
        if wr_drop >= self.win_rate_drop_threshold:
            reasons.append(f"Win rate fell by {wr_drop:.1%} (from {active_snap.baseline_win_rate:.1%} to {post_win_rate:.1%})")
        if sharpe_drop >= self.sharpe_drop_threshold:
            reasons.append(f"Sharpe ratio fell by {sharpe_drop:.1%} (from {active_snap.baseline_sharpe:.2f} to {post_sharpe:.2f})")
        if dd_increase >= self.max_dd_increase_threshold:
            reasons.append(f"Drawdown surged by {dd_increase:.1%} (from {active_snap.baseline_dd_pct:.1f}% to {post_dd_pct:.1f}%)")

        if reasons:
            combined_reason = "; ".join(reasons)
            logger.warning("Degradation detected: %s. Rolling back to version %d", combined_reason, prev_snap.version)

            # Rollback: pop current bad snapshot and revert
            self.snapshots.pop()
            self.active_version = prev_snap.version

            return RollbackEvent(
                triggered=True,
                version_reverted_to=prev_snap.version,
                reason=combined_reason,
                reverted_parameters=dict(prev_snap.parameters),
                degradation_metrics={
                    "wr_drop": round(wr_drop, 4),
                    "sharpe_drop": round(sharpe_drop, 4),
                    "dd_increase": round(dd_increase, 4),
                },
            )

        return RollbackEvent(
            triggered=False,
            version_reverted_to=self.active_version,
            reason="Performance within acceptable tolerance",
            reverted_parameters=current_parameters,
            degradation_metrics={"wr_drop": round(wr_drop, 4), "sharpe_drop": round(sharpe_drop, 4)},
        )


@dataclass
class RollbackDecision:
    should_rollback: bool
    rolling_mean_r: float = 0.0
    baseline_mean_r: float = 0.0
    delta_r: float = 0.0
    lcb_95: float = 0.0
    gate1_fired: bool = False
    gate2_fired: bool = False
    reason: str = ""
    n_trades: int = 0


class DualGateRollback:
    """Plan §4 dual-gate rollback evaluator.

    Both gates must fire to trigger rollback:
      Gate 1: rolling_mean_R - baseline_R < -abs_tolerance_r (-0.35R)
      Gate 2: LCB_95%(ΔR) < 0 (lower bound of 95% one-sided confidence interval)
    """

    def __init__(
        self,
        window: int = 40,
        abs_tolerance_r: float = 0.35,
    ) -> None:
        self.window = window
        self.abs_tolerance_r = abs_tolerance_r

    def evaluate(
        self,
        r_series: list[float],
        baseline_mean_r: float,
    ) -> RollbackDecision:
        window_r = r_series[-self.window :]
        n = len(window_r)

        if n < 10:
            return RollbackDecision(
                should_rollback=False,
                n_trades=n,
                reason=f"Insufficient trades ({n} < 10)",
            )

        rolling_mean_r = sum(window_r) / n
        delta_r = rolling_mean_r - baseline_mean_r

        # Sample variance and standard error
        variance = sum((r - rolling_mean_r) ** 2 for r in window_r) / max(1, n - 1)
        std_err = (variance / n) ** 0.5
        # Conservative t-critical value: 1.645 for large n, 2.045 for n <= 30
        t_crit = 1.645 if n > 30 else 2.045
        lcb_95 = delta_r - t_crit * std_err

        gate1 = delta_r < -self.abs_tolerance_r
        gate2 = lcb_95 < 0.0
        should_rollback = gate1 and gate2

        if should_rollback:
            reason = (
                f"ROLLBACK TRIGGERED: ΔR={delta_r:.3f} < -{self.abs_tolerance_r} "
                f"AND LCB95={lcb_95:.3f} < 0"
            )
        else:
            reason = (
                f"ACCEPTABLE: ΔR={delta_r:.3f} (gate1={gate1}), "
                f"LCB95={lcb_95:.3f} (gate2={gate2})"
            )

        return RollbackDecision(
            should_rollback=should_rollback,
            rolling_mean_r=round(rolling_mean_r, 4),
            baseline_mean_r=round(baseline_mean_r, 4),
            delta_r=round(delta_r, 4),
            lcb_95=round(lcb_95, 4),
            gate1_fired=gate1,
            gate2_fired=gate2,
            reason=reason,
            n_trades=n,
        )
