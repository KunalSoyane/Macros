"""
core/strategies/breakout.py — Breakout strategy (built-in, v1).

Signal logic (BULLISH_TREND or BEARISH_TREND only):
  BUY:  close > donchian.upper  AND  volume > volume_ratio_min × avg_volume
  SELL: close < donchian.lower  AND  volume > volume_ratio_min × avg_volume
        (SELL only in BEARISH_TREND / RISK_OFF)

Disabled in CHOPPY_RANGE / HIGH_VOLATILITY — breakouts in ranging markets
are noise.

Confidence = volume surge ratio normalised to [0.5, 1.0].
"""

from __future__ import annotations

from core.analysis.indicators import TechnicalSnapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.base import BaseStrategy
from core.strategies.proposal import Proposal
from core.strategies.sizing import compute_sl_tp, size_proposal

_BUY_REGIMES = frozenset({"BULLISH_TREND"})
_SELL_REGIMES = frozenset({"BEARISH_TREND", "RISK_OFF"})
_ACTIVE_REGIMES = _BUY_REGIMES | _SELL_REGIMES


class BreakoutStrategy(BaseStrategy):
    """
    Donchian channel breakout with volume confirmation.

    Parameters:
      volume_ratio_min:  minimum volume / avg_volume for confirmation (default 1.5).
      atr_sl_mult:       ATR multiplier for SL (default 1.5).
      atr_tp_mult:       ATR multiplier for TP (default 3.0).
    """

    name = "breakout"
    version = "1.0.0"

    def __init__(
        self,
        volume_ratio_min: float = 1.5,
        atr_sl_mult: float = 1.5,
        atr_tp_mult: float = 3.0,
        equity: float = 1000.0,
        max_risk_pct: float = 2.0,
        max_leverage: float = 5.0,
    ) -> None:
        self.volume_ratio_min = volume_ratio_min
        self.atr_sl_mult = atr_sl_mult
        self.atr_tp_mult = atr_tp_mult
        self.equity = equity
        self.max_risk_pct = max_risk_pct
        self.max_leverage = max_leverage
        # volume context must be injected externally (not in TechnicalSnapshot)
        # runner sets these before calling generate()
        self._volume: float = 0.0
        self._avg_volume: float = 1.0

    def set_volume_context(self, volume: float, avg_volume: float) -> None:
        """Inject volume data from candle_data (pure data, no I/O)."""
        self._volume = volume
        self._avg_volume = avg_volume if avg_volume > 0 else 1.0

    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        self.last_reject = None
        if regime.regime_label not in _ACTIVE_REGIMES:
            self.last_reject = "regime_not_allowed"
            return None

        price = snapshot.last_close
        if price <= 0 or snapshot.atr_14 <= 0:
            self.last_reject = "invalid_price_or_atr"
            return None

        volume_ratio = self._volume / self._avg_volume
        if volume_ratio < self.volume_ratio_min:
            self.last_reject = "volume_surge_unmet"
            return None

        dc = snapshot.donchian

        # ── BUY breakout ──────────────────────────────────────────────────────
        if price > dc.upper and regime.regime_label in _BUY_REGIMES:
            side = "BUY"
        # ── SELL breakout ─────────────────────────────────────────────────────
        elif price < dc.lower and regime.regime_label in _SELL_REGIMES:
            side = "SELL"
        else:
            self.last_reject = "donchian_band_unmet"
            return None

        # Confidence: volume surge, normalised [0.5, 1.0]
        surge_score = min((volume_ratio - 1.0) / 3.0, 1.0)  # 1.5x → 0.17, 4.5x → 1.0
        confidence = min(0.5 + 0.5 * surge_score, 1.0)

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
                "donchian_upper": dc.upper,
                "donchian_lower": dc.lower,
                "donchian_mid": dc.mid,
                "volume": self._volume,
                "avg_volume": self._avg_volume,
                "volume_ratio": round(volume_ratio, 3),
                "atr_14": snapshot.atr_14,
                "price": price,
                "regime": regime.regime_label,
            },
            regime_label=regime.regime_label,
            sector="",
        )
