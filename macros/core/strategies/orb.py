"""
core/strategies/orb.py — Opening Range Breakout (ORB) Strategy Plugin (v1.0.0).

Specification:
  - Supported products: equity_intraday only
  - Opening Range: First 3 five-minute candles (9:15 - 9:30 IST)
  - Signals:
      * LONG:  close > opening_range_high AND volume > 1.5x avg(20)
      * SHORT: close < opening_range_low  AND volume > 1.5x avg(20)
  - Stop Loss: Opposite side of the opening range
  - Take Profit: 2R (Reward:Risk = 2.0)
  - Filter 1 (Cost): Skip if range% < min_stop_pct or cost_R > MAX_COST_R
  - Filter 2 (Regime): Trend only (ADX(14) > 25). ADX 20-25 or < 20 emits nothing.
  - Filter 3 (Volatility): Skip symbols with daily ATR% < DAILY_ATR_MIN_PCT (2.0%)
"""

from __future__ import annotations

import logging

try:
    from config import settings
except ImportError:
    try:
        from macros.config import settings
    except ImportError:
        settings = None

from core.analysis.indicators import TechnicalSnapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.base import BaseStrategy
from core.strategies.proposal import Proposal
from core.strategies.sizing import size_proposal
from exec.fees import evaluate_cost_gate

logger = logging.getLogger(__name__)

_TREND_REGIMES = frozenset({"BULLISH_TREND", "BEARISH_TREND", "RISK_OFF"})


class ORBStrategy(BaseStrategy):
    """
    Opening Range Breakout Strategy (pure function plugin).
    """

    name = "orb"
    version = "1.0.0"
    supported_products = ("equity_intraday",)

    def __init__(
        self,
        volume_mult: float = 1.5,
        rr_ratio: float = 2.0,
        equity: float = 1000.0,
        max_risk_pct: float = 2.0,
        max_leverage: float = 5.0,
        daily_atr_min_pct: float = 2.0,
        adx_min: float = 25.0,
        max_atr_mult: float | None = None,
    ) -> None:
        self.volume_mult = volume_mult
        self.rr_ratio = rr_ratio
        self.equity = equity
        self.max_risk_pct = max_risk_pct
        self.max_leverage = max_leverage
        self.daily_atr_min_pct = daily_atr_min_pct
        self.adx_min = adx_min
        if max_atr_mult is not None:
            self.max_atr_mult = max_atr_mult
        else:
            self.max_atr_mult = getattr(settings, "ORB_MAX_ATR_MULT", 3.0) if settings else 3.0
        self._volume: float | None = None
        self._avg_volume: float | None = None

    def set_volume_context(self, volume: float, avg_volume: float) -> None:
        """Optional injection of volume context if not inside snapshot."""
        self._volume = volume
        self._avg_volume = avg_volume if avg_volume > 0 else 1.0

    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        """
        Evaluate ORB signal on symbol.
        Returns Proposal or None.
        """
        self.last_reject = None
        # 1. Trading mode gate: intraday must be enabled
        if settings is not None and not getattr(settings, "INTRADAY_ENABLED", True):
            self.last_reject = "intraday_disabled"
            return None

        # 2. Product eligibility: equity_intraday only (no crypto)
        sym_upper = symbol.upper()
        if any(c in sym_upper for c in ("USDT", "BTC", "ETH", "SOL")):
            self.last_reject = "crypto_ineligible"
            return None

        # 3. Regime gate: trend only (ADX(14) > 25.0)
        adx_val = snapshot.adx_14
        if adx_val is None:
            self.last_reject = "adx_none"
            return None  # fail closed: ADX not computed
        if adx_val <= self.adx_min:
            self.last_reject = "adx_below_min"
            return None

        if regime.regime_label not in _TREND_REGIMES:
            self.last_reject = "regime_not_trend"
            return None

        # 4. Volatility filter: daily ATR% >= DAILY_ATR_MIN_PCT
        daily_atr_pct = snapshot.daily_atr_pct
        if daily_atr_pct == 0.0:
            self.last_reject = "daily_atr_fail_closed"
            return None  # fail closed: daily bars not supplied
        if daily_atr_pct < self.daily_atr_min_pct:
            self.last_reject = "daily_atr_below_min"
            return None

        # 5. Opening range validation
        range_high = getattr(snapshot, "opening_range_high", None)
        range_low = getattr(snapshot, "opening_range_low", None)
        if range_high is None or range_low is None:
            self.last_reject = "opening_range_none"
            return None

        range_dist = range_high - range_low
        price = snapshot.last_close
        if range_dist <= 0 or price <= 0:
            self.last_reject = "invalid_range_dist_or_price"
            return None

        # 6. Volume confirmation: volume > 1.5x avg(20)
        if self._volume is not None and self._avg_volume is not None:
            vol_ratio = self._volume / self._avg_volume
        else:
            vol_ratio = getattr(snapshot, "volume_ratio_20", 1.0)

        if vol_ratio <= self.volume_mult:
            self.last_reject = "volume_surge_unmet"
            return None

        # 7. Directional signal
        if price > range_high and regime.regime_label in ("BULLISH_TREND",):
            side = "BUY"
            entry_price = price
            sl = range_low  # SL at opposite side of opening range
            stop_dist = entry_price - sl
            tp = round(entry_price + self.rr_ratio * stop_dist, 2)
        elif price < range_low and regime.regime_label in ("BEARISH_TREND", "RISK_OFF"):
            side = "SELL"
            entry_price = price
            sl = range_high  # SL at opposite side of opening range
            stop_dist = sl - entry_price
            tp = round(entry_price - self.rr_ratio * stop_dist, 2)
        else:
            self.last_reject = "range_unbroken"
            return None

        if stop_dist <= 0:
            self.last_reject = "invalid_stop_dist"
            return None

        # Cap ORB stop distance at N x 5m ATR. Reject proposal beyond cap.
        atr_5m = snapshot.atr_14
        if atr_5m > 0 and self.max_atr_mult > 0:
            max_allowed_stop = self.max_atr_mult * atr_5m
            if stop_dist > max_allowed_stop:
                logger.warning(
                    "orb_stop_cap_exceeded: symbol=%s stop_dist=%.2f > cap=%.2f (%.1fx ATR=%.2f) — rejecting proposal",
                    symbol, stop_dist, max_allowed_stop, self.max_atr_mult, atr_5m
                )
                self.last_reject = "orb_stop_cap_exceeded"
                return None

        # 8. Cost Gate & min_stop_pct check
        range_pct = (range_dist / entry_price) * 100.0
        gate = evaluate_cost_gate(
            entry_price=entry_price,
            sl=sl,
            tp=tp,
            product_profile="equity_intraday",
        )

        # Skip if range% < min_stop_pct or cost gate vetoes
        if not gate.passed or range_pct < (gate.min_stop_pct * 100.0):
            self.last_reject = f"cost_gate_veto:{gate.reject_reason or 'cost_R'}"
            return None

        # 9. Wilson-Kelly Sizing
        sizing = size_proposal(
            side=side,
            entry_price=entry_price,
            sl=sl,
            equity=self.equity,
            max_risk_pct=self.max_risk_pct,
            max_leverage=self.max_leverage,
            product="equity_intraday",
            rr=self.rr_ratio,
            cost_r=gate.cost_R,
        )

        if sizing.requested_qty <= 0:
            self.last_reject = "zero_qty_sizing"
            return None

        # Confidence: normalized volume surge [0.5, 1.0]
        surge_score = min((vol_ratio - 1.0) / 3.0, 1.0)
        confidence = min(0.5 + 0.5 * surge_score, 1.0)

        return Proposal(
            strategy=self.name,
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            sl=sl,
            tp=tp,
            requested_qty=sizing.requested_qty,
            risk_pct=sizing.risk_pct,
            confidence=round(confidence, 4),
            reasoning={
                "opening_range_high": range_high,
                "opening_range_low": range_low,
                "range_dist": range_dist,
                "range_pct": round(range_pct, 4),
                "min_stop_pct": round(gate.min_stop_pct * 100.0, 4),
                "volume_ratio": round(vol_ratio, 3),
                "adx_14": round(adx_val, 4) if adx_val is not None else None,
                "cost_R": round(gate.cost_R, 4),
                "expected_edge_R": round(gate.expected_edge_R, 4),
                "breakeven_p": round(gate.breakeven_p, 4),
                "price": price,
            },
            regime_label=regime.regime_label,
            sector="",
            product="equity_intraday",
            rr=self.rr_ratio,
            cost_r=gate.cost_R,
            p_star=gate.breakeven_p,
        )
