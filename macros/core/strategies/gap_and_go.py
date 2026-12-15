"""
core/strategies/gap_and_go.py — Gap and Go Strategy Plugin (v1.0.0).

Specification:
  - Supported products: equity_intraday only
  - Signals:
      * gap% >= 1.5% (or <= -1.5% for shorts)
      * first-15-min volume >= 2.0x 20-day avg first-15-min volume
      * LONG:  break of first-15-min high (price > first_15m_high)
      * SHORT: break of first-15-min low  (price < first_15m_low)
  - Stop Loss:
      * LONG:  first-15-min low
      * SHORT: first-15-min high
  - Take Profit: 2R (Reward:Risk = 2.0)
  - Cost Gate:
      * Veto if cost_R > MAX_COST_R (0.25) or E <= 0 or stop_pct < min_stop_pct
  - Regime Filter:
      * Trend only (ADX(14) > 25.0). ADX 20-25 emits nothing.
      * Volatility: daily ATR% >= DAILY_ATR_MIN_PCT (2.0%)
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


class GapAndGoStrategy(BaseStrategy):
    """
    Gap and Go Strategy with first-15-min volume surge confirmation.
    """

    name = "gap_and_go"
    version = "1.0.0"
    supported_products = ("equity_intraday",)

    def __init__(
        self,
        min_gap_pct: float = 1.5,
        min_volume_mult: float = 2.0,
        rr_ratio: float = 2.0,
        equity: float = 1000.0,
        max_risk_pct: float = 2.0,
        max_leverage: float = 5.0,
        daily_atr_min_pct: float = 2.0,
        adx_min: float = 25.0,
    ) -> None:
        self.min_gap_pct = min_gap_pct
        self.min_volume_mult = min_volume_mult
        self.rr_ratio = rr_ratio
        self.equity = equity
        self.max_risk_pct = max_risk_pct
        self.max_leverage = max_leverage
        self.daily_atr_min_pct = daily_atr_min_pct
        self.adx_min = adx_min
        self._volume: float | None = None
        self._avg_volume: float | None = None

    def set_volume_context(self, volume: float, avg_volume: float) -> None:
        """Inject 15-min volume and 20-day average 15-min volume."""
        self._volume = volume
        self._avg_volume = avg_volume if avg_volume > 0 else 1.0

    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        """
        Evaluate Gap and Go signal on symbol.
        Returns Proposal or None.
        """
        self.last_reject = None

        # 1. Trading mode gate: intraday must be enabled
        if settings is not None and not getattr(settings, "INTRADAY_ENABLED", True):
            self.last_reject = "intraday_disabled"
            return None

        # 2. Product eligibility: equity_intraday only
        sym_upper = symbol.upper()
        if any(c in sym_upper for c in ("USDT", "BTC", "ETH", "SOL")):
            self.last_reject = "crypto_symbol"
            return None

        # 3. Regime gate: trend only (ADX(14) > 25.0)
        adx_val = snapshot.adx_14
        if adx_val is None:
            self.last_reject = "adx_none"
            return None  # fail closed
        if adx_val <= self.adx_min:
            self.last_reject = "adx_too_low"
            return None

        if regime.regime_label not in _TREND_REGIMES:
            self.last_reject = "regime_not_trend"
            return None

        # 4. Volatility filter: daily ATR% >= DAILY_ATR_MIN_PCT
        daily_atr_pct = snapshot.daily_atr_pct
        if daily_atr_pct == 0.0:
            self.last_reject = "daily_atr_zero"
            return None  # fail closed: daily bars not supplied
        if daily_atr_pct < self.daily_atr_min_pct:
            self.last_reject = "daily_atr_low"
            return None

        # 5. Gap validation: gap% >= 1.5%
        gap_pct = getattr(snapshot, "gap_pct", 0.0)
        if abs(gap_pct) < self.min_gap_pct:
            self.last_reject = "gap_too_small"
            return None

        # 6. First-15-min volume confirmation: >= 2x 20-day avg
        if self._volume is not None and self._avg_volume is not None:
            vol_ratio = self._volume / self._avg_volume
        else:
            vol_ratio = getattr(
                snapshot, "first_15m_volume_ratio", getattr(snapshot, "volume_ratio_20", 1.0)
            )

        if vol_ratio < self.min_volume_mult:
            self.last_reject = "volume_low"
            return None

        # 7. First-15-min high/low levels
        range_high = getattr(snapshot, "first_15m_high", None) or getattr(
            snapshot, "opening_range_high", None
        )
        range_low = getattr(snapshot, "first_15m_low", None) or getattr(
            snapshot, "opening_range_low", None
        )
        if range_high is None or range_low is None:
            self.last_reject = "no_or_range"
            return None

        price = snapshot.last_close
        if range_high <= range_low or price <= 0:
            self.last_reject = "invalid_range_or_price"
            return None

        # 8. Directional breakout:
        # LONG: gap >= 1.5%, break above 15m high, BULLISH_TREND
        if (
            gap_pct >= self.min_gap_pct
            and price > range_high
            and regime.regime_label in ("BULLISH_TREND",)
        ):
            side = "BUY"
            entry_price = price
            sl = range_low
            stop_dist = entry_price - sl
            tp = round(entry_price + self.rr_ratio * stop_dist, 2)
        # SHORT: gap <= -1.5%, break below 15m low, BEARISH_TREND / RISK_OFF
        elif (
            gap_pct <= -self.min_gap_pct
            and price < range_low
            and regime.regime_label in ("BEARISH_TREND", "RISK_OFF")
        ):
            side = "SELL"
            entry_price = price
            sl = range_high
            stop_dist = sl - entry_price
            tp = round(entry_price - self.rr_ratio * stop_dist, 2)
        else:
            self.last_reject = "no_directional_signal"
            return None

        if stop_dist <= 0:
            self.last_reject = "zero_stop_dist"
            return None

        # 9. Cost Gate & min_stop_pct check
        gate = evaluate_cost_gate(
            entry_price=entry_price,
            sl=sl,
            tp=tp,
            product_profile="equity_intraday",
        )

        stop_pct = stop_dist / entry_price
        if not gate.passed or stop_pct < gate.min_stop_pct:
            self.last_reject = "cost_gate_fail"
            return None

        # 10. Sizing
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
            self.last_reject = "zero_qty"
            return None

        # Confidence: combined gap factor and volume factor [0.60, 0.95]
        gap_factor = min(abs(gap_pct) / 4.0, 1.0)
        vol_factor = min(vol_ratio / 4.0, 1.0)
        confidence = min(0.60 + 0.20 * gap_factor + 0.15 * vol_factor, 0.95)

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
                "gap_pct": round(gap_pct, 2),
                "first_15m_volume_ratio": round(vol_ratio, 2),
                "first_15m_high": range_high,
                "first_15m_low": range_low,
                "adx_14": adx_val,
                "cost_R": round(gate.cost_R, 4),
                "expected_edge_R": round(gate.expected_edge_R, 4),
                "breakeven_p": round(gate.breakeven_p, 4),
                "min_stop_pct": round(gate.min_stop_pct * 100.0, 4),
                "price": price,
            },
            regime_label=regime.regime_label,
            sector="",
            product="equity_intraday",
            rr=self.rr_ratio,
            cost_r=gate.cost_R,
            p_star=gate.breakeven_p,
        )
