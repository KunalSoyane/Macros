"""
core/strategies/squeeze_breakout.py — Squeeze Breakout Strategy Plugin (v1.0.0).

Specification:
  - Supported products: equity_intraday, crypto
  - Squeeze logic:
      * Squeeze occurs when Bollinger Bands(20, 2.0σ) is inside Keltner Channel(20, 1.5*ATR).
      * After release, enter on close outside band in direction of 12-bar momentum:
          - LONG:  close > bb_upper and momentum_12 > 0 (BULLISH_TREND)
          - SHORT: close < bb_lower and momentum_12 < 0 (BEARISH_TREND / RISK_OFF)
  - Stop Loss:
      * SMA20 or 1.5*ATR, whichever is tighter (closer to entry price), but >= min_stop_pct.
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


class SqueezeBreakoutStrategy(BaseStrategy):
    """
    Squeeze Breakout with Bollinger inside Keltner release and momentum confirmation.
    """

    name = "squeeze_breakout"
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
        sl_atr_mult: float = 1.5,
    ) -> None:
        self.rr_ratio = rr_ratio
        self.equity = equity
        self.max_risk_pct = max_risk_pct
        self.max_leverage = max_leverage
        self.daily_atr_min_pct = daily_atr_min_pct
        self.adx_min = adx_min
        self.sl_atr_mult = sl_atr_mult

    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        """
        Evaluate Squeeze Breakout signal on symbol.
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
            self.last_reject = "adx_too_low"
            return None

        if regime.regime_label not in _TREND_REGIMES:
            self.last_reject = "regime_not_trend"
            return None

        # 3. Volatility filter: daily ATR% >= daily_atr_min_pct
        daily_atr_pct = snapshot.daily_atr_pct
        if daily_atr_pct == 0.0:
            self.last_reject = "daily_atr_zero"
            return None  # fail closed: daily bars not supplied
        if daily_atr_pct < self.daily_atr_min_pct:
            self.last_reject = "daily_atr_low"
            return None

        price = snapshot.last_close
        atr_val = snapshot.atr_14
        if price <= 0 or atr_val <= 0:
            self.last_reject = "invalid_price_or_atr"
            return None

        # 4. Squeeze status check
        is_squeeze = getattr(snapshot, "is_squeeze", False)
        bb_u = getattr(snapshot, "bb_upper", 0.0)
        bb_l = getattr(snapshot, "bb_lower", 0.0)
        kelt_u = getattr(snapshot, "keltner_upper", 0.0)
        kelt_l = getattr(snapshot, "keltner_lower", 0.0)

        # Still inside squeeze -> no breakout
        if is_squeeze:
            self.last_reject = "still_in_squeeze"
            return None
        if bb_u > 0 and kelt_u > 0 and bb_l > 0 and kelt_l > 0:
            if bb_u < kelt_u and bb_l > kelt_l:
                self.last_reject = "still_in_squeeze"
                return None

        squeeze_released = getattr(snapshot, "squeeze_released", False)
        if not squeeze_released:
            self.last_reject = "squeeze_not_released"
            return None

        momentum_12 = getattr(snapshot, "momentum_12", 0.0)

        # 5. Signal check
        # LONG: close > bb_upper and momentum_12 > 0
        long_condition = (
            bb_u > 0
            and price > bb_u
            and momentum_12 > 0
            and regime.regime_label in ("BULLISH_TREND",)
        )

        # SHORT: close < bb_lower and momentum_12 < 0
        short_condition = (
            bb_l > 0
            and price < bb_l
            and momentum_12 < 0
            and regime.regime_label in ("BEARISH_TREND", "RISK_OFF")
        )

        sma20 = getattr(snapshot, "sma_20", 0.0)

        if long_condition:
            side = "BUY"
            entry_price = price
            atr_sl = entry_price - self.sl_atr_mult * atr_val
            # Tighter stop is closer to entry (higher price)
            if 0 < sma20 < entry_price:
                sl = round(max(atr_sl, sma20), 2)
            else:
                sl = round(atr_sl, 2)
            stop_dist = entry_price - sl
            tp = round(entry_price + self.rr_ratio * stop_dist, 2)
        elif short_condition:
            side = "SELL"
            entry_price = price
            atr_sl = entry_price + self.sl_atr_mult * atr_val
            # Tighter stop is closer to entry (lower price)
            if sma20 > entry_price:
                sl = round(min(atr_sl, sma20), 2)
            else:
                sl = round(atr_sl, 2)
            stop_dist = sl - entry_price
            tp = round(entry_price - self.rr_ratio * stop_dist, 2)
        else:
            self.last_reject = "no_signal_condition"
            return None

        if stop_dist <= 0:
            self.last_reject = "zero_stop_dist"
            return None

        # 6. Cost Gate & min_stop_pct check
        try:
            gate = evaluate_cost_gate(
                entry_price=entry_price,
                sl=sl,
                tp=tp,
                product_profile=product_profile,
            )
        except Exception as exc:
            logger.warning("Cost gate check failed for %s: %s", symbol, exc)
            self.last_reject = "cost_gate_exception"
            return None

        stop_pct = stop_dist / entry_price
        if not gate.passed or stop_pct < gate.min_stop_pct:
            self.last_reject = "cost_gate_fail"
            return None

        # 7. Sizing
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
            self.last_reject = "zero_qty"
            return None

        # 8. Confidence: momentum strength + ADX strength [0.55, 0.90]
        mom_score = min(abs(momentum_12) / (atr_val if atr_val > 0 else 1.0), 1.0)
        adx_score = min(max(0.0, (adx_val - 25.0) / 25.0), 1.0)
        confidence = min(0.55 + 0.20 * mom_score + 0.15 * adx_score, 0.90)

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
                "bb_upper": bb_u,
                "bb_lower": bb_l,
                "keltner_upper": kelt_u,
                "keltner_lower": kelt_l,
                "momentum_12": momentum_12,
                "sma_20": sma20,
                "atr_14": atr_val,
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
