"""
core/strategies/momentum.py — Momentum strategy (built-in, v1).

Signal logic:
  BUY:  EMA9 > EMA21 > EMA50  AND  close > VWAP  AND  RSI > rsi_min
  SELL: EMA9 < EMA21 < EMA50  AND  close < VWAP  AND  RSI < (100 - rsi_min)
        (SELL only generated in BEARISH_TREND or RISK_OFF regime)

Confidence is scaled by:
  - RSI distance from neutral (50)
  - EMA spread normalised by ATR (how strongly aligned the trend is)

Allowed imports: math, core.analysis.indicators, core.strategies.base,
                 core.strategies.proposal, core.strategies.sizing
"""

from __future__ import annotations

from core.analysis.indicators import TechnicalSnapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.base import BaseStrategy
from core.strategies.proposal import Proposal
from core.strategies.sizing import compute_sl_tp, size_proposal


class MomentumStrategy(BaseStrategy):
    """
    EMA-alignment + VWAP + RSI momentum strategy.

    Parameters (from DB strategies.params, overridable by learner):
      rsi_min:      minimum RSI for BUY signal (default 55)
      atr_sl_mult:  ATR multiplier for stop-loss (default 1.5)
      atr_tp_mult:  ATR multiplier for take-profit (default 3.0)
    """

    name = "momentum"
    version = "1.0.0"

    def __init__(
        self,
        rsi_min: float = 55.0,
        atr_sl_mult: float = 1.5,
        atr_tp_mult: float = 3.0,
        equity: float = 1000.0,
        max_risk_pct: float = 2.0,
        max_leverage: float = 5.0,
    ) -> None:
        self.rsi_min = rsi_min
        self.atr_sl_mult = atr_sl_mult
        self.atr_tp_mult = atr_tp_mult
        self.equity = equity
        self.max_risk_pct = max_risk_pct
        self.max_leverage = max_leverage

    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        self.last_reject = None
        price = snapshot.last_close
        if price <= 0 or snapshot.atr_14 <= 0:
            self.last_reject = "invalid_price_or_atr"
            return None

        # ── BUY signal ────────────────────────────────────────────────────────
        bullish_ema = snapshot.ema_9 > snapshot.ema_21 > snapshot.ema_50
        above_vwap = price > snapshot.vwap
        rsi_ok_buy = snapshot.rsi_14 > self.rsi_min

        # ── SELL signal (only in bearish / risk-off regimes) ──────────────────
        bearish_ema = snapshot.ema_9 < snapshot.ema_21 < snapshot.ema_50
        below_vwap = price < snapshot.vwap
        rsi_ok_sell = snapshot.rsi_14 < (100 - self.rsi_min)
        bearish_regime = regime.regime_label in ("BEARISH_TREND", "RISK_OFF")

        # ── Optional symmetric BUY regime gate (default OFF) ─────────────────
        buy_regime_gate_active = False
        try:
            from config import settings as _s
            buy_regime_gate_active = getattr(_s, "MOMENTUM_BUY_REGIME_GATE", False)
        except Exception:
            pass
        bullish_regime = regime.regime_label in ("BULLISH_TREND", "RISK_ON")
        if bullish_ema and above_vwap and rsi_ok_buy:
            if buy_regime_gate_active and not bullish_regime:
                self.last_reject = "buy_regime_gate"
                return None
            side = "BUY"
        elif bearish_ema and below_vwap and rsi_ok_sell and bearish_regime:
            side = "SELL"
        else:
            self.last_reject = "trend_or_rsi_unmet"
            return None

        # ── Confidence ────────────────────────────────────────────────────────
        rsi_distance = abs(snapshot.rsi_14 - 50) / 50   # 0-1
        ema_spread = abs(snapshot.ema_9 - snapshot.ema_50) / max(snapshot.atr_14, 1e-9)
        ema_score = min(ema_spread / 5.0, 1.0)           # normalise to 0-1
        confidence = min(0.4 + 0.3 * rsi_distance + 0.3 * ema_score, 1.0)

        # ── Sizing ────────────────────────────────────────────────────────────
        sl, tp = compute_sl_tp(
            side=side,
            entry_price=price,
            atr=snapshot.atr_14,
            atr_sl_mult=self.atr_sl_mult,
            atr_tp_mult=self.atr_tp_mult,
        )
        sizing = size_proposal(
            side=side,
            entry_price=price,
            sl=sl,
            equity=self.equity,
            max_risk_pct=self.max_risk_pct,
            max_leverage=self.max_leverage,
        )
        if sizing.requested_qty == 0:
            self.last_reject = "zero_qty_sizing"
            return None

        return Proposal(
            strategy=self.name,
            symbol=symbol,
            side=side,
            entry_price=price,
            sl=sl,
            tp=tp,
            requested_qty=sizing.requested_qty,
            risk_pct=sizing.risk_pct,
            confidence=round(confidence, 4),
            reasoning={
                "ema_9": snapshot.ema_9,
                "ema_21": snapshot.ema_21,
                "ema_50": snapshot.ema_50,
                "rsi_14": snapshot.rsi_14,
                "atr_14": snapshot.atr_14,
                "vwap": snapshot.vwap,
                "price": price,
                "regime": regime.regime_label,
                "rsi_min": self.rsi_min,
            },
            regime_label=regime.regime_label,
            sector="",  # set by runner
        )
