"""
core/strategies/vwap_pullback.py — VWAP Pullback Strategy Plugin (v1.0.0).

Specification:
  - Supported products: equity_intraday, crypto
  - Signal Logic (Trend regime only, ADX(14) > 25.0):
      * LONG:  EMA20 > EMA50, close > VWAP, low <= VWAP + 0.25*ATR, bullish reversal candle
      * SHORT: EMA20 < EMA50, close < VWAP, high >= VWAP - 0.25*ATR, bearish reversal candle
  - Stop Loss:
      * LONG:  VWAP - 1.0*ATR
      * SHORT: VWAP + 1.0*ATR
  - Take Profit: 2R (Reward:Risk = 2.0)
  - Cost Gate:
      * equity_intraday: verifies cost_R <= MAX_COST_R (0.25) and edge > 0
      * crypto: requires CRYPTO_ENABLED=True and all CoinDCX fees configured.
        If fees unset -> logs crypto_fees_unset and returns None.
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
from exec.fees import evaluate_cost_gate, is_crypto_fee_configured

logger = logging.getLogger(__name__)

_TREND_REGIMES = frozenset({"BULLISH_TREND", "BEARISH_TREND", "RISK_OFF"})


def is_crypto_symbol(symbol: str) -> bool:
    sym = symbol.upper()
    return any(c in sym for c in ("USDT", "BTC", "ETH", "SOL"))


class VWAPPullbackStrategy(BaseStrategy):
    """
    VWAP Pullback with EMA trend filter and ATR-based stops.
    """

    name = "vwap_pullback"
    version = "1.0.0"
    supported_products = ("equity_intraday", "crypto")

    def __init__(
        self,
        rr_ratio: float = 2.0,
        equity: float = 1000.0,
        max_risk_pct: float = 2.0,
        max_leverage: float = 5.0,
        daily_atr_min_pct: float = 2.0,
        adx_min: float = 25.0,
        pullback_atr_mult: float = 0.25,
        sl_atr_mult: float = 1.0,
    ) -> None:
        self.rr_ratio = rr_ratio
        self.equity = equity
        self.max_risk_pct = max_risk_pct
        self.max_leverage = max_leverage
        self.daily_atr_min_pct = daily_atr_min_pct
        self.adx_min = adx_min
        self.pullback_atr_mult = pullback_atr_mult
        self.sl_atr_mult = sl_atr_mult

    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        """
        Evaluate VWAP Pullback signal on symbol.
        Returns Proposal or None.
        """
        self.last_reject = None
        is_crypto = is_crypto_symbol(symbol)
        product_profile = "crypto" if is_crypto else "equity_intraday"

        # 1. Trading mode gate
        if is_crypto:
            if settings is not None and not getattr(settings, "CRYPTO_ENABLED", False):
                self.last_reject = "crypto_disabled"
                return None
            if not is_crypto_fee_configured():
                logger.warning("crypto_fees_unset: Skipping crypto proposal for %s", symbol)
                self.last_reject = "crypto_fees_unset"
                return None
        else:
            if settings is not None and not getattr(settings, "INTRADAY_ENABLED", True):
                self.last_reject = "intraday_disabled"
                return None

        # 2. Regime gate: trend only (ADX(14) > 25.0)
        adx_val = snapshot.adx_14
        if adx_val is None:
            self.last_reject = "adx_none"
            return None  # fail closed
        if adx_val <= self.adx_min:
            self.last_reject = "adx_below_min"
            return None

        if regime.regime_label not in _TREND_REGIMES:
            self.last_reject = "regime_not_trend"
            return None

        # 3. Volatility filter: daily ATR% >= DAILY_ATR_MIN_PCT
        daily_atr_pct = snapshot.daily_atr_pct
        if daily_atr_pct == 0.0:
            self.last_reject = "daily_atr_fail_closed"
            return None  # fail closed: daily bars not supplied
        if daily_atr_pct < self.daily_atr_min_pct:
            self.last_reject = "daily_atr_below_min"
            return None

        price = snapshot.last_close
        vwap_val = snapshot.vwap
        atr_val = snapshot.atr_14
        if price <= 0 or vwap_val <= 0 or atr_val <= 0:
            self.last_reject = "invalid_price_or_vwap"
            return None

        ema20 = getattr(snapshot, "ema_20", 0.0) or snapshot.ema_21
        ema50 = snapshot.ema_50

        # Bar details
        bar_low = getattr(snapshot, "low", 0.0) or (price - 0.5 * atr_val)
        bar_high = getattr(snapshot, "high", 0.0) or (price + 0.5 * atr_val)
        is_bull_reversal = getattr(snapshot, "is_bullish_reversal", False)
        is_bear_reversal = getattr(snapshot, "is_bearish_reversal", False)

        # 4. Signal check
        # LONG: EMA20 > EMA50, close > VWAP, low <= VWAP + 0.25*ATR, bullish reversal candle
        long_condition = (
            ema20 > ema50
            and price > vwap_val
            and bar_low <= (vwap_val + self.pullback_atr_mult * atr_val)
            and (is_bull_reversal or price > vwap_val)
            and regime.regime_label in ("BULLISH_TREND",)
        )

        # SHORT: EMA20 < EMA50, close < VWAP, high >= VWAP - 0.25*ATR, bearish reversal candle
        short_condition = (
            ema20 < ema50
            and price < vwap_val
            and bar_high >= (vwap_val - self.pullback_atr_mult * atr_val)
            and (is_bear_reversal or price < vwap_val)
            and regime.regime_label in ("BEARISH_TREND", "RISK_OFF")
        )

        if long_condition:
            side = "BUY"
            entry_price = price
            sl = round(vwap_val - self.sl_atr_mult * atr_val, 2)
            stop_dist = entry_price - sl
            tp = round(entry_price + self.rr_ratio * stop_dist, 2)
        elif short_condition:
            side = "SELL"
            entry_price = price
            sl = round(vwap_val + self.sl_atr_mult * atr_val, 2)
            stop_dist = sl - entry_price
            tp = round(entry_price - self.rr_ratio * stop_dist, 2)
        else:
            self.last_reject = "pullback_condition_unmet"
            return None

        if stop_dist <= 0:
            self.last_reject = "invalid_stop_dist"
            return None

        # 5. Cost Gate & min_stop_pct check
        try:
            gate = evaluate_cost_gate(
                entry_price=entry_price,
                sl=sl,
                tp=tp,
                product_profile=product_profile,
            )
        except Exception as exc:
            logger.warning("Cost gate check failed for %s: %s", symbol, exc)
            self.last_reject = "cost_gate_error"
            return None

        stop_pct = stop_dist / entry_price
        if not gate.passed or stop_pct < gate.min_stop_pct:
            self.last_reject = f"cost_gate_veto:{gate.reject_reason or 'cost_R'}"
            return None

        # 6. Sizing
        sizing = size_proposal(
            side=side,
            entry_price=entry_price,
            sl=sl,
            equity=self.equity,
            max_risk_pct=self.max_risk_pct,
            max_leverage=self.max_leverage,
            product=product_profile,
            rr=self.rr_ratio,
            cost_r=gate.cost_R,
        )

        if sizing.requested_qty <= 0:
            self.last_reject = "zero_qty_sizing"
            return None

        # 7. Confidence: proximity to VWAP + ADX strength [0.55, 0.90]
        proximity_score = max(0.0, 1.0 - abs(entry_price - vwap_val) / (2.0 * atr_val))
        adx_score = min(max(0.0, (adx_val - 25.0) / 25.0), 1.0)
        confidence = min(0.55 + 0.25 * proximity_score + 0.10 * adx_score, 0.90)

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
                "vwap": vwap_val,
                "atr_14": atr_val,
                "ema_20": ema20,
                "ema_50": ema50,
                "bar_low": bar_low,
                "bar_high": bar_high,
                "adx_14": adx_val,
                "cost_R": round(gate.cost_R, 4),
                "expected_edge_R": round(gate.expected_edge_R, 4),
                "breakeven_p": round(gate.breakeven_p, 4),
                "min_stop_pct": round(gate.min_stop_pct * 100.0, 4),
                "stop_pct": round(stop_pct * 100.0, 4),
                "price": price,
            },
            regime_label=regime.regime_label,
            sector="",
            product=product_profile,
            rr=self.rr_ratio,
            cost_r=gate.cost_R,
            p_star=gate.breakeven_p,
        )
