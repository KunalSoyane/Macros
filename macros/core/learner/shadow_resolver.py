"""
core/learner/shadow_resolver.py - Simulates counterfactual outcomes of unexecuted proposals.

Phase 3.2 & 3.3 specification:
- Realized R is calculated NET of fees and slippage using exec/fees.py.
- Both realized_r_gross and realized_r_net are returned.
- Entry = next candle's Open * (1 + 0.05%) for LONG, (1 - 0.05%) for SHORT.
- SL-first intra-candle rule: within each bar, evaluate SL hit before TP hit.
- System fault vs Model mistake:
  system_fault is set to True ONLY for infrastructure/data failures.
  Model mistakes (e.g. high-confidence losing trade) have system_fault=False and are NEVER excluded.
- Brier score is retained as a calibration metric per confidence bucket.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from exec.fees import calculate_single_leg_fee

logger = logging.getLogger(__name__)

DEFAULT_SLIPPAGE = 0.0005  # 0.05%
BRIER_CALIBRATION_THRESHOLD = 0.35


@dataclass
class ShadowResult:
    prediction_id: int
    symbol: str
    strategy_name: str
    realized_r: float         # Equivalent to realized_r_net
    realized_r_gross: float
    realized_r_net: float
    is_win: bool
    is_fault: bool            # Retained for legacy backward compatibility
    system_fault: bool        # False for normal model mistakes; True only for infra failures
    brier_score: float        # Calibration metric: (confidence - outcome)^2
    exit_reason: str          # "SL" | "TP" | "TIMEOUT"


class ShadowResolver:
    """Simulates outcomes of unexecuted proposals using subsequent candle sequences net of fees."""

    def __init__(self, slippage_pct: float = DEFAULT_SLIPPAGE) -> None:
        self.slippage_pct = slippage_pct

    def resolve(
        self,
        proposals: list[dict[str, Any]],
        future_candles: dict[str, list[dict[str, Any]]],
    ) -> list[ShadowResult]:
        """Simulate trade execution for each proposal against following candles net of fees."""
        results: list[ShadowResult] = []

        for p in proposals:
            sym = str(p.get("symbol", ""))
            pid = p.get("id")
            candles = future_candles.get(sym, []) or (future_candles.get(pid, []) if pid is not None else []) or (future_candles.get(str(pid), []) if pid is not None else [])
            if not candles:
                continue

            side = str(p.get("predicted_direction", "LONG")).upper()
            if side not in ("LONG", "SHORT", "BUY", "SELL"):
                side = "LONG"
            is_long = side in ("LONG", "BUY")

            entry_nominal = float(p.get("entry_price") or candles[0].get("open", 0.0))
            if entry_nominal <= 0.0:
                continue

            # First available candle's open with execution slippage penalty
            entry_open = float(candles[0].get("open", entry_nominal))
            if is_long:
                entry = entry_open * (1.0 + self.slippage_pct)
            else:
                entry = entry_open * (1.0 - self.slippage_pct)

            sl = float(p.get("sl") or p.get("sl_price") or 0.0)
            tp = float(p.get("tp") or p.get("tp_price") or 0.0)
            risk = abs(entry - sl)
            if risk <= 0.0:
                continue

            qty = int(p.get("requested_qty") or p.get("qty") or 1)
            conf = float(p.get("predicted_confidence", 0.5))

            exit_price = entry
            exit_reason = "TIMEOUT"

            # Walk forward through subsequent bars strictly after entry candle
            eval_candles = candles[1:] if len(candles) > 1 else candles
            for c in eval_candles:
                low = float(c.get("low", 0.0))
                high = float(c.get("high", 0.0))

                if is_long:
                    # SL-first rule: check stop-loss hit first
                    if sl > 0 and low <= sl:
                        exit_price = sl
                        exit_reason = "SL"
                        break
                    if tp > 0 and high >= tp:
                        exit_price = tp
                        exit_reason = "TP"
                        break
                else:
                    # Short side: check stop-loss hit first (high >= sl)
                    if sl > 0 and high >= sl:
                        exit_price = sl
                        exit_reason = "SL"
                        break
                    if tp > 0 and low <= tp:
                        exit_price = tp
                        exit_reason = "TP"
                        break

            # If timed out without hitting SL/TP, exit at the last candle's close
            if exit_reason == "TIMEOUT" and eval_candles:
                exit_price = float(eval_candles[-1].get("close", entry))

            # ── Gross PnL and Fees Calculation ──────────────────────────
            gross_pnl_per_share = (exit_price - entry) if is_long else (entry - exit_price)
            gross_pnl = qty * gross_pnl_per_share

            entry_fee = calculate_single_leg_fee(entry * qty, side="BUY" if is_long else "SELL")
            exit_fee = calculate_single_leg_fee(exit_price * qty, side="SELL" if is_long else "BUY")
            total_fees = entry_fee + exit_fee

            net_pnl = gross_pnl - total_fees
            planned_risk_inr = max(1.0, qty * risk)

            realized_r_gross = round(gross_pnl / planned_risk_inr, 4)
            realized_r_net = round(net_pnl / planned_risk_inr, 4)
            is_win = realized_r_net > 0.0

            # Brier calibration score: (confidence - binary_outcome)^2
            actual_label = 1.0 if (gross_pnl > 0.0) else 0.0
            brier_score = round((conf - actual_label) ** 2, 4)

            # System fault vs model mistake:
            # Model mistakes are NEVER flagged as system faults
            is_system_fault = bool(p.get("system_fault", False))
            is_legacy_fault = brier_score > BRIER_CALIBRATION_THRESHOLD

            results.append(
                ShadowResult(
                    prediction_id=int(p.get("id") or p.get("prediction_id", 0)),
                    symbol=sym,
                    strategy_name=str(p.get("strategy_name", "")),
                    realized_r=realized_r_net,
                    realized_r_gross=realized_r_gross,
                    realized_r_net=realized_r_net,
                    is_win=is_win,
                    is_fault=is_legacy_fault,
                    system_fault=is_system_fault,
                    brier_score=brier_score,
                    exit_reason=exit_reason,
                )
            )

        return results
