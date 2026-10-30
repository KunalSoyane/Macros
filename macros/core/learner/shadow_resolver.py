"""core/learner/shadow_resolver.py - Simulates outcomes of unexecuted proposals.

Plan specification:
- Entry = next candle's Open * (1 + 0.05%) for LONG, (1 - 0.05%) for SHORT.
- SL-first intra-candle rule: within each bar, evaluate SL hit before TP hit.
- Returns R-multiple: (exit_price - entry) / abs(entry - sl).
- Tags is_fault=True if Brier error > 0.35.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_SLIPPAGE = 0.0005  # 0.05%
BRIER_FAULT_THRESHOLD = 0.35


@dataclass
class ShadowResult:
    prediction_id: int
    symbol: str
    strategy_name: str
    realized_r: float
    is_win: bool
    is_fault: bool
    exit_reason: str  # "SL" | "TP" | "TIMEOUT"


class ShadowResolver:
    """Simulates outcomes of unexecuted proposals using subsequent candle sequences."""

    def __init__(self, slippage_pct: float = DEFAULT_SLIPPAGE) -> None:
        self.slippage_pct = slippage_pct

    def resolve(
        self,
        proposals: list[dict[str, Any]],
        future_candles: dict[str, list[dict[str, Any]]],
    ) -> list[ShadowResult]:
        """Simulate trade execution for each proposal against following candles."""
        results: list[ShadowResult] = []

        for p in proposals:
            sym = str(p.get("symbol", ""))
            candles = future_candles.get(sym, [])
            if not candles:
                continue

            side = str(p.get("predicted_direction", "LONG")).upper()
            if side not in ("LONG", "SHORT", "BUY", "SELL"):
                side = "LONG"
            is_long = side in ("LONG", "BUY")

            entry_nominal = float(p.get("entry_price") or candles[0].get("open", 0.0))
            if entry_nominal <= 0.0:
                continue

            # First available candle's open with slippage penalty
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

            conf = float(p.get("predicted_confidence", 0.5))

            exit_price = entry
            exit_reason = "TIMEOUT"

            # Walk forward through subsequent bars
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

            pnl = (exit_price - entry) if is_long else (entry - exit_price)
            realized_r = pnl / risk
            is_win = realized_r > 0.0

            # Brier score evaluation: (confidence - binary_outcome)^2
            actual_label = 1.0 if is_win else 0.0
            brier_error = (conf - actual_label) ** 2
            is_fault = brier_error > BRIER_FAULT_THRESHOLD

            results.append(
                ShadowResult(
                    prediction_id=int(p.get("id") or p.get("prediction_id", 0)),
                    symbol=sym,
                    strategy_name=str(p.get("strategy_name", "")),
                    realized_r=round(realized_r, 4),
                    is_win=is_win,
                    is_fault=is_fault,
                    exit_reason=exit_reason,
                )
            )

        return results

