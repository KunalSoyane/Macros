"""
macros/pine/strategy.py — BaseStrategy Plugin Adapter for Converted Pine Strategies.

Enables any declarative PineRuleIR to execute inside the BacktestEngine or StrategyRunner.
"""

from __future__ import annotations

from typing import Any
import pandas as pd

from core.analysis.indicators import TechnicalSnapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.base import BaseStrategy
from core.strategies.proposal import Proposal
from core.strategies.sizing import compute_sl_tp, size_proposal
from pine.interpreter import PineInterpreter
from pine.schema import PineRuleIR


class PineStrategy(BaseStrategy):
    """
    Adapter executing declarative PineRuleIR as a native Macros BaseStrategy.
    """

    version = "1.0.0"

    def __init__(
        self,
        ir: PineRuleIR,
        equity: float = 100000.0,
        max_risk_pct: float = 2.0,
        max_leverage: float = 5.0,
        param_overrides: dict[str, Any] | None = None,
    ) -> None:
        self.ir = ir
        self.name = ir.name.lower().replace(" ", "_").replace("-", "_")
        self.equity = equity
        self.max_risk_pct = max_risk_pct
        self.max_leverage = max_leverage
        self.interpreter = PineInterpreter(ir, param_overrides)

        # Rolling history per symbol: list of closes, highs, lows
        self._history: dict[str, list[dict[str, float]]] = {}

    def reset(self) -> None:
        """Reset historical memory between backtest runs."""
        self._history.clear()

    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        """
        Evaluate current candle snapshot against Pine declarative rules.
        Emits a Proposal if entry conditions trigger.
        """
        price = snapshot.last_close
        if price <= 0:
            return None

        atr_val = snapshot.atr_14 if snapshot.atr_14 > 0 else (price * 0.01)

        # Record bar into rolling history for crossover detection
        if symbol not in self._history:
            self._history[symbol] = []

        history = self._history[symbol]
        history.append({
            "close": price,
            "ema_9": snapshot.ema_9,
            "ema_21": snapshot.ema_21,
            "ema_50": snapshot.ema_50,
            "rsi_14": snapshot.rsi_14,
            "atr_14": atr_val,
        })
        # Keep recent 200 bars
        if len(history) > 200:
            self._history[symbol] = history[-200:]

        # Convert recent history to DataFrame to evaluate through PineInterpreter
        df_hist = pd.DataFrame(history)
        eval_res = self.interpreter.evaluate(df_hist)

        # Check entry rules
        side: str | None = None
        matched_rule_id = ""

        for entry in self.ir.entries:
            key = f"entry_{entry.id}"
            if key in eval_res:
                mask = eval_res[key]
                if not mask.empty and bool(mask.iloc[-1]):
                    side = "BUY" if entry.action == "buy" else "SELL"
                    matched_rule_id = entry.id
                    break

        if side is None:
            return None

        # Calculate SL / TP
        sl, tp = compute_sl_tp(
            side=side,
            entry_price=price,
            atr=atr_val,
            atr_sl_mult=1.5,
            atr_tp_mult=2.5,
        )

        sizing = size_proposal(
            side=side,
            entry_price=price,
            sl=sl,
            equity=self.equity,
            max_risk_pct=self.max_risk_pct,
            max_leverage=self.max_leverage,
        )

        qty = max(1, sizing.requested_qty)

        return Proposal(
            strategy=self.name,
            symbol=symbol,
            side=side,
            entry_price=price,
            sl=sl,
            tp=tp,
            requested_qty=qty,
            risk_pct=sizing.risk_pct,
            confidence=0.75,
            reasoning={
                "pine_strategy": self.ir.name,
                "rule_id": matched_rule_id,
                "last_close": price,
                "atr": atr_val,
            },
            regime_label=regime.regime_label,
            sector="UNKNOWN",
        )
