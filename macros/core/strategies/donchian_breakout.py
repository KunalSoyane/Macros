"""
core/strategies/donchian_breakout.py — Donchian Breakout Strategy Plugin (v1.0.0).

Specification:
  - Supported products: equity_delivery, crypto
  - Frequency: Daily bars / multiday swing.
  - Signal Logic (Trend regime only, ADX(14) > 25.0):
      * LONG:  close > 20-day high (BULLISH_TREND)
      * SHORT: close < 20-day low (BEARISH_TREND / RISK_OFF) — CRYPTO ONLY!
               Equity delivery shorting is strictly blocked.
  - Stop Loss:
      * Initial SL: entry ∓ 2.0 * ATR(14, daily).
      * Trail with 10-day low (for Long) or 10-day high (for Short), whichever is tighter.
  - Take Profit:
      * 3R (Reward:Risk = 3.0) or trailing exit.
  - Subject to MAX_HOLD_DAYS (default 30).
  - Cost Gate:
      * equity_delivery: verifies cost_R <= MAX_COST_R (0.25) including ₹20 DP charges.
        Requires MULTIDAY_ENABLED=True.
      * crypto: requires CRYPTO_ENABLED=True and CoinDCX fees configured.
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


class DonchianBreakoutStrategy(BaseStrategy):
    """
    20-day Donchian breakout multiday trend-following strategy with 10-day trailing stop.
    """

    name = "donchian_breakout"
    version = "1.0.0"
    supported_products = ("equity_delivery", "crypto")

    def __init__(
        self,
        rr_ratio: float = 3.0,
        equity: float = 50000.0,
        max_risk_pct: float = 2.0,
        max_leverage: float = 1.0,
        daily_atr_min_pct: float = 2.0,
        adx_min: float = 25.0,
        atr_sl_mult: float = 2.0,
        max_hold_days: int = 30,
    ) -> None:
        self.rr_ratio = rr_ratio
        self.equity = equity
        self.max_risk_pct = max_risk_pct
        self.max_leverage = max_leverage
        self.daily_atr_min_pct = daily_atr_min_pct
        self.adx_min = adx_min
        self.atr_sl_mult = atr_sl_mult
        self.max_hold_days = max_hold_days

    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        """
        Evaluate Donchian Breakout signal on symbol.
        Returns Proposal or None.
        """
        self.last_reject = None
        is_crypto = is_crypto_symbol(symbol)
        product_profile = "crypto" if is_crypto else "equity_delivery"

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
            if settings is not None and not getattr(settings, "MULTIDAY_ENABLED", False):
                self.last_reject = "multiday_disabled"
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

        # 3. Volatility filter: daily ATR% >= daily_atr_min_pct
        daily_atr_pct = snapshot.daily_atr_pct
        if daily_atr_pct == 0.0:
            self.last_reject = "daily_atr_fail_closed"
            return None  # fail closed: daily bars not supplied
        if daily_atr_pct < self.daily_atr_min_pct:
            self.last_reject = "daily_atr_below_min"
            return None

        price = snapshot.last_close
        atr_val = getattr(snapshot, "atr_14_daily", 0.0) or snapshot.atr_14
        if price <= 0 or atr_val <= 0:
            self.last_reject = "invalid_price_or_atr"
            return None

        # 4. 20-day high/low boundaries
        high_20 = getattr(snapshot, "donchian_20_high", 0.0) or snapshot.donchian.upper
        low_20 = getattr(snapshot, "donchian_20_low", 0.0) or snapshot.donchian.lower
        low_10 = getattr(snapshot, "donchian_10_low", 0.0)

        # 5. Signal check
        # LONG: close > 20-day high in BULLISH_TREND
        long_condition = (
            high_20 > 0
            and price > high_20
            and regime.regime_label in ("BULLISH_TREND",)
        )

        # SHORT: close < 20-day low in BEARISH_TREND / RISK_OFF (CRYPTO ONLY)
        # Rationale: In Indian cash equities (NSE), SEBI regulations strictly prohibit holding
        # short delivery positions overnight (multiday). Shorting cash equity requires same-day
        # squareoff (MIS). Because Donchian Breakout is a multiday swing strategy (max_hold_days=30),
        # shorting cash equities would cause exchange auction / penalty. Multiday shorting is
        # therefore intentionally restricted to crypto perpetuals / futures.
        short_condition = (
            is_crypto
            and low_20 > 0
            and price < low_20
            and regime.regime_label in ("BEARISH_TREND", "RISK_OFF")
        )

        if long_condition:
            side = "BUY"
            entry_price = price
            atr_sl = entry_price - self.atr_sl_mult * atr_val
            # Tighter stop with 10-day low
            if 0 < low_10 < entry_price:
                sl = round(max(atr_sl, low_10), 2)
            else:
                sl = round(atr_sl, 2)
            stop_dist = entry_price - sl
            tp = round(entry_price + self.rr_ratio * stop_dist, 2)
        elif short_condition:
            side = "SELL"
            entry_price = price
            atr_sl = entry_price + self.atr_sl_mult * atr_val
            sl = round(atr_sl, 2)
            stop_dist = sl - entry_price
            tp = round(entry_price - self.rr_ratio * stop_dist, 2)
        else:
            self.last_reject = "donchian_breakout_unmet"
            return None

        if stop_dist <= 0:
            self.last_reject = "invalid_stop_dist"
            return None

        # 6. Sizing
        # For delivery, leverage is capped at 1.0
        leverage = self.max_leverage if is_crypto else 1.0
        sizing = size_proposal(
            side=side,
            entry_price=entry_price,
            sl=sl,
            equity=self.equity,
            max_risk_pct=self.max_risk_pct,
            max_leverage=leverage,
            product=product_profile,
            rr=self.rr_ratio,
        )

        if sizing.requested_qty <= 0:
            self.last_reject = "zero_qty_sizing"
            return None

        # 7. Cost Gate & min_stop_pct check (evaluating with sized quantity for fixed fees like DP)
        try:
            gate = evaluate_cost_gate(
                entry_price=entry_price,
                sl=sl,
                tp=tp,
                qty=sizing.requested_qty,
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

        # 8. Confidence: breakout penetration + ADX strength [0.55, 0.90]
        breakout_dist = (price - high_20) if side == "BUY" else (low_20 - price)
        pen_score = min(max(0.0, breakout_dist / atr_val), 1.0)
        adx_score = min(max(0.0, (adx_val - 25.0) / 25.0), 1.0)
        confidence = min(0.55 + 0.20 * pen_score + 0.15 * adx_score, 0.90)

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
                "donchian_20_high": high_20,
                "donchian_20_low": low_20,
                "donchian_10_low": low_10,
                "atr_14_daily": atr_val,
                "adx_14": round(adx_val, 4) if adx_val is not None else None,
                "max_hold_days": self.max_hold_days,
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
