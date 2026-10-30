"""
core/learner/optimizer.py — Bounded parameter optimizer and invariant enforcement.

Enforces Phase 8 requirements & security gates:
  - Fuzz security gate: candidate outputs outside PARAM_BOUNDS are clamped/rejected.
  - Poisoned-outcome security gate: single-cycle adaptation step is strictly limited (<= max_step_size).
  - Zero environment file access, zero configuration file writes, and zero hard-cap references.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any

from config import settings

logger = logging.getLogger(__name__)


# Default immutable parameter boundaries
DEFAULT_BOUNDS: dict[str, tuple[float, float]] = {
    "strategy_weight": (0.1, 1.0),
    "confidence_threshold": (0.45, 0.85),
    "sizing_multiplier": (0.5, 2.0),
    "tp_multiplier": (1.6, 5.0),
    "sl_multiplier": (0.8, 2.5),
}


@dataclass
class ProposedAdjustment:
    param_name: str
    param_scope: str
    old_value: float
    new_value: float
    step_size: float
    reason: str
    is_clamped: bool
    is_valid: bool


class BoundedOptimizer:
    """
    Optimizes strategy execution multipliers and thresholds within safe bounds.
    """

    def __init__(
        self,
        max_step_size: float = 0.05,  # Max 5% change per cycle
        custom_bounds: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        self.max_step_size = max_step_size
        self.bounds = custom_bounds or dict(settings.PARAM_BOUNDS) or dict(DEFAULT_BOUNDS)

    def get_bounds(self, param_name: str) -> tuple[float, float]:
        """Retrieve min and max bounds for parameter (Phase C5 lockdown)."""
        # C5: Tightened parameter boundaries
        C5_BOUNDS: dict[str, tuple[float, float]] = {
            "confidence_threshold": (0.45, 0.85),
            "sl_multiplier": (0.8, 2.5),
            "atr_sl_mult": (0.8, 2.5),
            "tp_multiplier": (1.6, 5.0),
            "atr_tp_mult": (1.6, 5.0),
        }
        base = param_name.split(".")[0]
        if base in C5_BOUNDS:
            return C5_BOUNDS[base]
        if param_name in C5_BOUNDS:
            return C5_BOUNDS[param_name]
        return self.bounds.get(base, self.bounds.get(param_name, (0.1, 5.0)))

    def clamp_parameter(self, param_name: str, value: float) -> float:
        """
        Fuzz gate: Enforce strict bounding on any parameter value.
        Rejects NaNs and infinities by falling back to safe median.
        """
        lo, hi = self.get_bounds(param_name)
        if not math.isfinite(value):
            logger.warning("Non-finite value %s for %s; falling back to midpoint", value, param_name)
            return round((lo + hi) / 2.0, 4)

        return round(max(lo, min(hi, float(value))), 4)

    def compute_step(
        self,
        param_name: str,
        current_value: float,
        gradient_or_direction: float,  # Positive = increase, Negative = decrease
        scale: float = 1.0,
        scope: str = "global",
        reason: str = "Self-tuning cycle",
    ) -> ProposedAdjustment:
        """
        Compute bounded parameter update with single-cycle step limitation.

        Security Gate 3:
          Even if gradient_or_direction is extreme (e.g. from poisoned trades),
          the step taken is strictly capped to [-max_step_size, +max_step_size].
        """
        lo, hi = self.get_bounds(param_name)
        curr = self.clamp_parameter(param_name, current_value)

        # Sanitize gradient
        if not math.isfinite(gradient_or_direction):
            raw_delta = 0.0
        else:
            # Scale gradient into a small delta
            raw_delta = math.tanh(gradient_or_direction * scale) * self.max_step_size

        # Clamp step size strictly to [-max_step_size, +max_step_size]
        step = max(-self.max_step_size, min(self.max_step_size, raw_delta))
        candidate = curr + step

        # Clamp candidate to param bounds
        final_val = self.clamp_parameter(param_name, candidate)
        actual_step = round(final_val - curr, 4)
        is_clamped = (final_val != candidate)

        return ProposedAdjustment(
            param_name=param_name,
            param_scope=scope,
            old_value=curr,
            new_value=final_val,
            step_size=actual_step,
            reason=reason,
            is_clamped=is_clamped,
            is_valid=True,
        )

    def tune_multipliers(
        self,
        strategy_name: str,
        current_params: dict[str, float],
        win_rate: float,
        profit_factor: float,
        avg_trade_pnl: float,
    ) -> list[ProposedAdjustment]:
        """
        Generate bounded adjustments for TP/SL multipliers and sizing based on trade metrics.
        """
        adjustments: list[ProposedAdjustment] = []

        # 1. Tune sizing multiplier: if win_rate > 55% and PF > 1.3, step up sizing slightly; else step down
        sizing_curr = current_params.get("sizing_multiplier", 1.0)
        direction_sizing = 1.0 if (win_rate > 0.55 and profit_factor > 1.3) else (-1.0 if win_rate < 0.40 else 0.0)
        if direction_sizing != 0.0:
            adj = self.compute_step(
                "sizing_multiplier",
                sizing_curr,
                gradient_or_direction=direction_sizing,
                scope=strategy_name,
                reason=f"Win rate {win_rate:.2f}, PF {profit_factor:.2f}",
            )
            adjustments.append(adj)

        # 2. Tune TP multiplier: if PF > 1.5, allow TP to expand slightly
        tp_curr = current_params.get("tp_multiplier", 2.0)
        direction_tp = 0.5 if profit_factor > 1.5 else (-0.5 if profit_factor < 0.9 else 0.0)
        if direction_tp != 0.0:
            adj = self.compute_step(
                "tp_multiplier",
                tp_curr,
                gradient_or_direction=direction_tp,
                scope=strategy_name,
                reason=f"Profit factor {profit_factor:.2f}",
            )
            adjustments.append(adj)

        # 3. Tune SL multiplier: if win_rate is low, tighten SL
        sl_curr = current_params.get("sl_multiplier", 1.0)
        direction_sl = -0.5 if win_rate < 0.40 else (0.2 if win_rate > 0.60 else 0.0)
        if direction_sl != 0.0:
            adj = self.compute_step(
                "sl_multiplier",
                sl_curr,
                gradient_or_direction=direction_sl,
                scope=strategy_name,
                reason=f"Win rate {win_rate:.2f}",
            )
            adjustments.append(adj)

        return adjustments


_ATR_SL_GRID = [1.5, 2.0, 2.5]
_RR_GRID = [2.0, 2.5, 3.0]
GRID_PAIRS: list[tuple[float, float]] = [
    (atr, rr) for atr in _ATR_SL_GRID for rr in _RR_GRID if rr >= 2.0
]


@dataclass
class GridProposal:
    atr_sl_mult: float
    rr_ratio: float
    estimated_mean_r: float
    is_improvement: bool


class GridOptimizer:
    """Discrete grid search optimizer over (atr_sl_mult, rr_ratio) pairs.

    Enforces the One-Change-Per-Run rule: proposes at most ONE pair change per run,
    and returns None if the current configuration is already optimal.
    """

    def __init__(self, pairs: list[tuple[float, float]] | None = None) -> None:
        self.pairs = pairs or list(GRID_PAIRS)

    def select_best_pair(
        self,
        recent_trades: list[dict[str, Any]],
        current_atr_sl_mult: float = 2.0,
        current_rr_ratio: float = 2.0,
    ) -> GridProposal | None:
        if len(recent_trades) < 10:
            return None

        current_mean_r = (
            sum(float(t.get("realized_r", 0.0)) for t in recent_trades) / len(recent_trades)
        )
        best_r = current_mean_r
        best_pair: tuple[float, float] | None = None

        for atr_mult, rr in self.pairs:
            # Skip candidate if it matches the current parameters exactly
            if math.isclose(atr_mult, current_atr_sl_mult, abs_tol=1e-4) and math.isclose(
                rr, current_rr_ratio, abs_tol=1e-4
            ):
                continue

            sim_r = self._retroactive_eval(recent_trades, atr_mult, rr)
            # Require minimum meaningful improvement of 0.05R to switch
            if sim_r > best_r + 0.05:
                best_r = sim_r
                best_pair = (atr_mult, rr)

        if best_pair is None:
            return None

        return GridProposal(
            atr_sl_mult=best_pair[0],
            rr_ratio=best_pair[1],
            estimated_mean_r=round(best_r, 4),
            is_improvement=True,
        )

    def _retroactive_eval(
        self,
        trades: list[dict[str, Any]],
        atr_mult: float,
        rr: float,
    ) -> float:
        """Retroactively calculate average R-multiple across trades under new multipliers."""
        r_total = 0.0
        count = len(trades)
        if count == 0:
            return 0.0

        for t in trades:
            entry = float(t.get("entry_price") or t.get("entry") or 0.0)
            atr = float(t.get("atr", 0.0))
            side = str(t.get("side", "LONG")).upper()
            is_long = side in ("LONG", "BUY")

            if entry <= 0.0 or atr <= 0.0:
                # If high-fidelity price/ATR metadata is absent, fallback to realized_r
                r_total += float(t.get("realized_r", 0.0))
                continue

            new_sl = (entry - atr * atr_mult) if is_long else (entry + atr * atr_mult)
            risk = abs(entry - new_sl)
            new_tp = (entry + risk * rr) if is_long else (entry - risk * rr)

            low = float(t.get("candle_low", 0.0))
            high = float(t.get("candle_high", 0.0))

            if is_long:
                if low > 0.0 and low <= new_sl:
                    r_total += -1.0
                elif high > 0.0 and high >= new_tp:
                    r_total += rr
                else:
                    r_total += float(t.get("realized_r", 0.0))
            else:
                if high > 0.0 and high >= new_sl:
                    r_total += -1.0
                elif low > 0.0 and low <= new_tp:
                    r_total += rr
                else:
                    r_total += float(t.get("realized_r", 0.0))

        return r_total / count
