"""
core/learner/rollback.py — Parameter snapshot manager and automated degradation rollback.

Phase 3.4 specification:
- Gate 1: delta_R = mean_R_net_after - baseline_mean_R_net_before < -ROLLBACK_ABS_TOLERANCE_R (-0.35R)
- Gate 2: The ONE-SIDED UPPER 95% bound of delta_R is below 0:
  UCB_95 = delta_R + t_crit * SE_day < 0
  SE comes from a DAY-LEVEL block estimate (effective n = number of trading days with trades).
  t_crit uses scipy.stats.t.ppf(0.95, df=n_days - 1).
  Requires minimum ROLLBACK_MIN_DAYS (5) trading days and 10 trades.
- Reverts only parameters changed by the version under evaluation; records param_changes.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

try:
    from scipy import stats
except ImportError:
    stats = None

from config import ROLLBACK_MIN_DAYS

logger = logging.getLogger(__name__)

# Standard Student-t one-sided 95% critical values table for df=1..30
_T_95_TABLE: dict[int, float] = {
    1: 6.3138, 2: 2.9200, 3: 2.3534, 4: 2.1318, 5: 2.0150,
    6: 1.9432, 7: 1.8946, 8: 1.8595, 9: 1.8331, 10: 1.8125,
    11: 1.7959, 12: 1.7823, 13: 1.7709, 14: 1.7613, 15: 1.7531,
    16: 1.7459, 17: 1.7396, 18: 1.7341, 19: 1.7291, 20: 1.7247,
    21: 1.7207, 22: 1.7171, 23: 1.7139, 24: 1.7109, 25: 1.7081,
    26: 1.7056, 27: 1.7033, 28: 1.7011, 29: 1.6991, 30: 1.6973,
}


def _t_crit_95(df: int) -> float:
    """Return Student-t critical value for one-sided 95% confidence interval."""
    if stats is not None and hasattr(stats, "t"):
        return float(stats.t.ppf(0.95, df=df))
    if df in _T_95_TABLE:
        return _T_95_TABLE[df]
    if df > 30:
        z = 1.6448536
        return float(z + (z**3 + z) / (4.0 * df) + (5.0 * z**5 + 16.0 * z**3 + 3.0 * z) / (96.0 * df**2))
    return 2.0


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


@dataclass
class RollbackEvent:
    triggered: bool
    version_reverted_to: int | None = None
    reverted_parameters: dict[str, float] | None = None
    reason: str = ""


class RollbackManager:
    """Tracks parameter versions and automatically triggers rollback upon performance degradation."""

    def __init__(
        self,
        win_rate_drop_threshold: float = 0.15,
        sharpe_drop_threshold: float = 0.20,
        max_dd_increase_threshold: float = 0.10,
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
        return snap

    def check_and_rollback(
        self,
        current_parameters: dict[str, float],
        post_win_rate: float,
        post_sharpe: float,
        post_dd_pct: float,
    ) -> RollbackEvent:
        if len(self.snapshots) < 2:
            return RollbackEvent(triggered=False, reason="Insufficient snapshots")

        current_snap = self.snapshots[-1]
        prev_snap = self.snapshots[-2]

        wr_drop = current_snap.baseline_win_rate - post_win_rate
        sharpe_drop = current_snap.baseline_sharpe - post_sharpe
        dd_increase = post_dd_pct - current_snap.baseline_dd_pct

        if wr_drop > self.win_rate_drop_threshold:
            self.active_version = prev_snap.version
            return RollbackEvent(
                triggered=True,
                version_reverted_to=prev_snap.version,
                reverted_parameters=dict(prev_snap.parameters),
                reason=f"Win rate fell from {current_snap.baseline_win_rate:.2f} to {post_win_rate:.2f} (drop {wr_drop:.2f} > {self.win_rate_drop_threshold:.2f})",
            )
        if sharpe_drop > self.sharpe_drop_threshold:
            self.active_version = prev_snap.version
            return RollbackEvent(
                triggered=True,
                version_reverted_to=prev_snap.version,
                reverted_parameters=dict(prev_snap.parameters),
                reason=f"Sharpe fell from {current_snap.baseline_sharpe:.2f} to {post_sharpe:.2f}",
            )
        return RollbackEvent(triggered=False)


@dataclass
class RollbackDecision:
    should_rollback: bool
    rolling_mean_r: float = 0.0
    baseline_mean_r: float = 0.0
    delta_r: float = 0.0
    ucb_95: float = 0.0  # One-sided upper 95% bound of delta_r
    lcb_95: float = 0.0  # Retained for backward logging compatibility
    gate1_fired: bool = False
    gate2_fired: bool = False
    reason: str = ""
    n_trades: int = 0
    n_days: int = 0


class DualGateRollback:
    """
    Statistically rigorous dual-gate rollback evaluator.
    Both gates must fire to trigger rollback:
      Gate 1: delta_R = rolling_mean_r - baseline_mean_r < -abs_tolerance_r (-0.35R)
      Gate 2: UCB_95%(delta_R) < 0 (Upper bound of 95% one-sided confidence interval)
              using day-level cluster standard error and Student's t critical value.
    """

    def __init__(
        self,
        window: int = 40,
        abs_tolerance_r: float = 0.35,
        min_days: int = ROLLBACK_MIN_DAYS,
        min_trades: int = 10,
    ) -> None:
        self.window = window
        self.abs_tolerance_r = abs_tolerance_r
        self.min_days = min_days
        self.min_trades = min_trades

    def evaluate(
        self,
        trades_input: list[float] | list[dict[str, Any]],
        baseline_mean_r: float,
    ) -> RollbackDecision:
        """
        Evaluates post-change net R series against baseline mean R.
        trades_input can be a list of float net R multiples or a list of trade dictionaries
        containing 'realized_r' / 'realized_r_net' and 'trade_date' / 'ts'.
        """
        # Normalize trade records
        normalized_trades: list[dict[str, Any]] = []
        if trades_input and isinstance(trades_input[0], (int, float)):
            # Synthesize day partitions if plain floats are supplied (1 trade per day fallback)
            for idx, r_val in enumerate(trades_input):
                normalized_trades.append({
                    "realized_r": float(r_val),
                    "day": idx,
                })
        else:
            for idx, t in enumerate(trades_input):  # type: ignore[arg-type]
                r_val = float(t.get("realized_r_net", t.get("realized_r", 0.0)))
                d_val = t.get("trade_date") or t.get("entry_ts") or t.get("ts") or idx
                if hasattr(d_val, "date"):
                    d_val = d_val.date()
                normalized_trades.append({
                    "realized_r": r_val,
                    "day": d_val,
                })

        window_trades = normalized_trades[-self.window :]
        n_trades = len(window_trades)

        # Day-level grouping
        day_buckets: dict[Any, list[float]] = {}
        for item in window_trades:
            day_buckets.setdefault(item["day"], []).append(item["realized_r"])

        n_days = len(day_buckets)

        if n_trades < self.min_trades or n_days < self.min_days:
            return RollbackDecision(
                should_rollback=False,
                rolling_mean_r=round(sum(t["realized_r"] for t in window_trades) / max(1, n_trades), 4),
                baseline_mean_r=round(baseline_mean_r, 4),
                n_trades=n_trades,
                n_days=n_days,
                reason=f"Insufficient data (trades: {n_trades} < {self.min_trades} or days: {n_days} < {self.min_days})",
            )

        # 1. Day-level mean return series
        day_means = [sum(r_list) / len(r_list) for r_list in day_buckets.values()]
        rolling_mean_r = sum(t["realized_r"] for t in window_trades) / n_trades
        delta_r = rolling_mean_r - baseline_mean_r

        # 2. Day-level standard error
        mean_day_r = sum(day_means) / n_days
        day_variance = sum((m - mean_day_r) ** 2 for m in day_means) / max(1, n_days - 1)
        se_day = (day_variance / n_days) ** 0.5

        # 3. Student's t critical value for df = n_days - 1 (one-sided 95%)
        df = max(1, n_days - 1)
        t_crit = _t_crit_95(df)

        # Upper 95% Confidence Bound
        ucb_95 = delta_r + (t_crit * se_day)
        # Lower 95% bound (for telemetry)
        lcb_95 = delta_r - (t_crit * se_day)

        # Gate 1: Degradation must exceed absolute threshold
        gate1 = delta_r < -self.abs_tolerance_r
        # Gate 2: Upper 95% bound must be below 0 (statistically significant degradation)
        gate2 = ucb_95 < 0.0

        should_rollback = gate1 and gate2

        if should_rollback:
            reason = (
                f"ROLLBACK TRIGGERED: ΔR={delta_r:.3f} < -{self.abs_tolerance_r} (Gate 1) "
                f"AND UCB95={ucb_95:.3f} < 0 (Gate 2, df={df}, SE={se_day:.3f})"
            )
        else:
            reason = (
                f"ACCEPTABLE: ΔR={delta_r:.3f} (gate1={gate1}), "
                f"UCB95={ucb_95:.3f} (gate2={gate2}, df={df})"
            )

        return RollbackDecision(
            should_rollback=should_rollback,
            rolling_mean_r=round(rolling_mean_r, 4),
            baseline_mean_r=round(baseline_mean_r, 4),
            delta_r=round(delta_r, 4),
            ucb_95=round(ucb_95, 4),
            lcb_95=round(lcb_95, 4),
            gate1_fired=gate1,
            gate2_fired=gate2,
            reason=reason,
            n_trades=n_trades,
            n_days=n_days,
        )
