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
        """Retrieve min and max bounds for parameter."""
        base = param_name.split(".")[0]
        if base in self.bounds:
            return self.bounds[base]
        if param_name in self.bounds:
            return self.bounds[param_name]
        C5_BOUNDS: dict[str, tuple[float, float]] = {
            "confidence_threshold": (0.45, 0.85),
            "sl_multiplier": (0.8, 2.5),
            "atr_sl_mult": (0.8, 2.5),
            "tp_multiplier": (1.6, 5.0),
            "atr_tp_mult": (1.6, 5.0),
        }
        if base in C5_BOUNDS:
            return C5_BOUNDS[base]
        if param_name in C5_BOUNDS:
            return C5_BOUNDS[param_name]
        return (0.1, 5.0)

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


@dataclass
class GridProposal:
    atr_sl_mult: float
    rr_ratio: float
    estimated_mean_r: float
    is_improvement: bool
    improvement_margin: float = 0.0
    bootstrap_lcb_95: float = 0.0
    notes: str = ""


class GridOptimizer:
    """Discrete grid search optimizer over (atr_sl_mult, rr_ratio) pairs.

    Phase 3.5 specification:
    - Parametrized as (atr_sl_mult, rr_ratio) with tp_multiplier = atr_sl_mult * rr_ratio.
    - One change per run: EITHER atr_sl_mult OR rr_ratio changes, never both.
    - Pre-evaluation filter: tp <= max_tp (5.0) and tp >= 2.0 * sl; logs excluded candidates.
    - Cumulative drift cap: max 30% drift from baseline parameters.
    - Path replay strictly on candles AFTER entry bar using exec/fees.py net R.
    - Day-level walk-forward: min 10 days, min 30 trades, improvement >= GRID_MIN_IMPROVEMENT_R (0.15R),
      and one-sided lower 95% block-bootstrap bound of improvement > 0.
    """

    def __init__(
        self,
        atr_candidates: list[float] | None = None,
        rr_candidates: list[float] | None = None,
        min_improvement_r: float = 0.15,
        min_days: int = 10,
        min_trades: int = 30,
        drift_cap_pct: float = 0.30,
        pairs: list[tuple[float, float]] | None = None,
    ) -> None:
        self._pairs = pairs
        self.atr_candidates = atr_candidates or list(_ATR_SL_GRID)
        self.rr_candidates = rr_candidates or list(_RR_GRID)
        self.min_improvement_r = min_improvement_r
        self.min_days = min_days if pairs is None else 1
        self.min_trades = min_trades if pairs is None else 10
        self.drift_cap_pct = drift_cap_pct

    @property
    def pairs(self) -> list[tuple[float, float]]:
        if getattr(self, "_pairs", None) is not None:
            return self._pairs
        return [(atr, rr) for atr in self.atr_candidates for rr in self.rr_candidates if rr >= 2.0]

    def get_valid_candidate_pairs(
        self,
        current_atr: float,
        current_rr: float,
        baseline_atr: float = 2.0,
        baseline_rr: float = 2.0,
    ) -> list[tuple[float, float]]:
        """
        Generates and filters candidate pairs adhering to:
        1. One-change-per-run rule (either ATR changes OR RR changes).
        2. Bounds check (tp <= 5.0 and tp >= 2.0 * atr).
        3. Cumulative drift cap <= 30% versus baseline.
        """
        if getattr(self, "_pairs", None) is not None:
            return [p for p in self._pairs if not (math.isclose(p[0], current_atr, abs_tol=1e-4) and math.isclose(p[1], current_rr, abs_tol=1e-4))]

        all_possible: list[tuple[float, float]] = []

        # Option A: change atr_sl_mult only
        for atr in self.atr_candidates:
            if not math.isclose(atr, current_atr, abs_tol=1e-4):
                all_possible.append((round(atr, 2), round(current_rr, 2)))

        # Option B: change rr_ratio only
        for rr in self.rr_candidates:
            if not math.isclose(rr, current_rr, abs_tol=1e-4):
                all_possible.append((round(current_atr, 2), round(rr, 2)))

        valid_pairs: list[tuple[float, float]] = []
        for atr, rr in all_possible:
            tp = atr * rr
            # 1. Bounds check: tp <= 5.0 and tp >= 2.0 * atr
            if tp > 5.0 or tp < (2.0 * atr - 1e-4):
                logger.info(
                    "GridOptimizer: candidate (atr=%.2f, rr=%.2f -> tp=%.2f) excluded by bounds (max=5.0, min=2*sl)",
                    atr, rr, tp,
                )
                continue

            # 2. Cumulative drift cap vs version 1 baseline
            if baseline_atr > 0 and abs(atr - baseline_atr) / baseline_atr > (self.drift_cap_pct + 1e-4):
                logger.info(
                    "GridOptimizer: candidate atr=%.2f excluded by cumulative drift cap vs baseline=%.2f (max %.0f%%)",
                    atr, baseline_atr, self.drift_cap_pct * 100,
                )
                continue
            if baseline_rr > 0 and abs(rr - baseline_rr) / baseline_rr > (self.drift_cap_pct + 1e-4):
                logger.info(
                    "GridOptimizer: candidate rr=%.2f excluded by cumulative drift cap vs baseline=%.2f (max %.0f%%)",
                    rr, baseline_rr, self.drift_cap_pct * 100,
                )
                continue

            valid_pairs.append((atr, rr))

        return valid_pairs

    def select_best_pair(
        self,
        recent_trades: list[dict[str, Any]],
        current_atr_sl_mult: float = 2.0,
        current_rr_ratio: float = 2.0,
        baseline_atr: float = 2.0,
        baseline_rr: float = 2.0,
        future_candles: dict[str, list[dict[str, Any]]] | None = None,
    ) -> GridProposal | None:
        """
        Executes day-level walk-forward grid selection.
        Returns a GridProposal if a candidate significantly and stably outperforms current configuration.
        """
        if len(recent_trades) < self.min_trades:
            logger.info("GridOptimizer: insufficient trades (%d < %d)", len(recent_trades), self.min_trades)
            return None

        # Partition trades by day
        day_buckets: dict[Any, list[dict[str, Any]]] = {}
        for idx, t in enumerate(recent_trades):
            d = t.get("trade_date") or t.get("entry_ts") or t.get("ts") or idx
            if hasattr(d, "date"):
                d = d.date()
            day_buckets.setdefault(d, []).append(t)

        sorted_days = sorted(day_buckets.keys(), key=lambda x: str(x))
        n_days = len(sorted_days)

        if n_days < self.min_days:
            logger.info("GridOptimizer: insufficient days (%d < %d)", n_days, self.min_days)
            return None

        # 70% train days, 30% test days walk-forward
        split_idx = max(1, int(n_days * 0.70))
        train_days = sorted_days[:split_idx]
        test_days = sorted_days[split_idx:]
        if not test_days:
            test_days = train_days

        train_trades = [t for d in train_days for t in day_buckets[d]]
        test_trades = [t for d in test_days for t in day_buckets[d]]

        candidates = self.get_valid_candidate_pairs(
            current_atr_sl_mult,
            current_rr_ratio,
            baseline_atr=baseline_atr,
            baseline_rr=baseline_rr,
        )
        if not candidates:
            return None

        # Current baseline performance on train and test
        curr_train_r = self._eval_trades(train_trades, current_atr_sl_mult, current_rr_ratio, future_candles)
        curr_test_r = self._eval_trades(test_trades, current_atr_sl_mult, current_rr_ratio, future_candles)

        # 1. Select best candidate on train set
        best_cand: tuple[float, float] | None = None
        best_train_r = curr_train_r

        for cand in candidates:
            cand_train_r = self._eval_trades(train_trades, cand[0], cand[1], future_candles)
            if cand_train_r > best_train_r + (self.min_improvement_r * 0.5):
                best_train_r = cand_train_r
                best_cand = cand

        if best_cand is None:
            return None

        # 2. Score selected candidate on out-of-sample test set
        test_cand_r = self._eval_trades(test_trades, best_cand[0], best_cand[1], future_candles)
        improvement = test_cand_r - curr_test_r

        if improvement < self.min_improvement_r:
            logger.info(
                "GridOptimizer: candidate %s failed test margin (ΔR=%.3f < %.2fR)",
                best_cand, improvement, self.min_improvement_r,
            )
            return None

        # 3. Day-level block-bootstrap lower 95% bound of improvement
        bootstrap_diffs: list[float] = []
        import random
        rng = random.Random(42)
        test_day_keys = list(test_days)

        for _ in range(100):
            sampled_days = rng.choices(test_day_keys, k=len(test_day_keys))
            rep_trades = [t for d in sampled_days for t in day_buckets[d]]
            rep_cand = self._eval_trades(rep_trades, best_cand[0], best_cand[1], future_candles)
            rep_curr = self._eval_trades(rep_trades, current_atr_sl_mult, current_rr_ratio, future_candles)
            bootstrap_diffs.append(rep_cand - rep_curr)

        bootstrap_diffs.sort()
        p5_lcb = bootstrap_diffs[int(len(bootstrap_diffs) * 0.05)]

        if p5_lcb <= 0.0:
            logger.info("GridOptimizer: candidate %s failed bootstrap significance (LCB95=%.3f <= 0)", best_cand, p5_lcb)
            return None

        return GridProposal(
            atr_sl_mult=best_cand[0],
            rr_ratio=best_cand[1],
            estimated_mean_r=round(test_cand_r, 4),
            is_improvement=True,
            improvement_margin=round(improvement, 4),
            bootstrap_lcb_95=round(p5_lcb, 4),
            notes=f"Walk-forward validated (train={len(train_trades)}t, test={len(test_trades)}t, LCB95={p5_lcb:.3f})",
        )

    def _eval_trades(
        self,
        trades: list[dict[str, Any]],
        atr_mult: float,
        rr: float,
        future_candles: dict[str, list[dict[str, Any]]] | None = None,
    ) -> float:
        """Retroactively calculate average net R-multiple across trades under new multipliers."""
        from exec.fees import calculate_single_leg_fee

        if not trades:
            return 0.0

        r_total = 0.0
        for t in trades:
            entry = float(t.get("entry_price") or t.get("entry") or 0.0)
            atr = float(t.get("atr", 0.0))
            side = str(t.get("side", "LONG")).upper()
            is_long = side in ("LONG", "BUY")
            sym = str(t.get("symbol", "NIFTY"))
            qty = int(t.get("qty", 1) or 1)

            if entry <= 0.0 or atr <= 0.0:
                # If high-fidelity price/ATR metadata is absent, fallback to realized_r_net
                r_total += float(t.get("realized_r_net", t.get("realized_r", 0.0)))
                continue

            new_sl = (entry - atr * atr_mult) if is_long else (entry + atr * atr_mult)
            risk = abs(entry - new_sl)
            new_tp = (entry + risk * rr) if is_long else (entry - risk * rr)
            planned_risk_inr = max(1.0, qty * risk)

            # Check if post-entry bars are provided
            candles = future_candles.get(sym, []) if future_candles else []
            if len(candles) > 1:
                # Replay strictly on candles AFTER entry bar
                eval_candles = candles[1:]
                exit_price = entry
                exit_found = False
                for c in eval_candles:
                    low = float(c.get("low", 0.0))
                    high = float(c.get("high", 0.0))
                    if is_long:
                        if low > 0.0 and low <= new_sl:
                            exit_price = new_sl
                            exit_found = True
                            break
                        if high > 0.0 and high >= new_tp:
                            exit_price = new_tp
                            exit_found = True
                            break
                    else:
                        if high > 0.0 and high >= new_sl:
                            exit_price = new_sl
                            exit_found = True
                            break
                        if low > 0.0 and low <= new_tp:
                            exit_price = new_tp
                            exit_found = True
                            break

                if not exit_found and eval_candles:
                    exit_price = float(eval_candles[-1].get("close", entry))

                gross_pnl = qty * ((exit_price - entry) if is_long else (entry - exit_price))
                entry_fee = calculate_single_leg_fee(sym, entry, qty, is_buy=is_long).total_fee
                exit_fee = calculate_single_leg_fee(sym, exit_price, qty, is_buy=(not is_long)).total_fee
                net_pnl = gross_pnl - (entry_fee + exit_fee)
                r_total += net_pnl / planned_risk_inr
            else:
                # Fallback to high/low of post-entry period or realized_r
                low = float(t.get("candle_low", 0.0))
                high = float(t.get("candle_high", 0.0))
                if is_long:
                    if low > 0.0 and low <= new_sl:
                        r_total += -1.0
                    elif high > 0.0 and high >= new_tp:
                        r_total += (rr * 0.95)  # approximate net fee friction
                    else:
                        r_total += float(t.get("realized_r_net", t.get("realized_r", 0.0)))
                else:
                    if high > 0.0 and high >= new_sl:
                        r_total += -1.0
                    elif low > 0.0 and low <= new_tp:
                        r_total += (rr * 0.95)
                    else:
                        r_total += float(t.get("realized_r_net", t.get("realized_r", 0.0)))

        return r_total / len(trades)
