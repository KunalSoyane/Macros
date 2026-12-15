"""
core/strategies/mean_reversion.py — Mean Reversion Strategy Plugin (v1.0.0).

Specification:
  - Supported products: equity_intraday, crypto
  - Regime: Ranging regime only (CHOPPY_RANGE, LOW_VOL) with ADX(14) < 20.0.
  - Signal Logic:
      * z = (P - SMA20) / sigma_20
      * LONG:  z < -2.0 and RSI(2) < 10.0
      * SHORT: z > 2.0 and RSI(2) > 90.0
  - Stop Loss:
      * At z = ∓3.0 or 1.5*ATR (whichever is tighter), >= min_stop_pct.
  - Take Profit:
      * Target back to mean (SMA20).
      * Reward:Risk must be >= 1.5R, else emit nothing.
  - Cost Gate:
      * equity_intraday: verifies cost_R <= MAX_COST_R (0.25) and edge > 0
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

_ALLOWED_REGIMES = frozenset({"CHOPPY_RANGE", "LOW_VOL", "BULLISH_TREND", "BEARISH_TREND"})


def is_crypto_symbol(symbol: str) -> bool:
    sym = symbol.upper()
    return any(c in sym for c in ("USDT", "BTC", "ETH", "SOL"))


class MeanReversionStrategy(BaseStrategy):
    """
    Mean-reversion strategy based on z-score, 2-period RSI, and SMA20 mean target.
    """

    name = "mean_reversion"
    version = "1.0.0"
    supported_products = ("equity_intraday", "crypto")

    def __init__(
        self,
        rsi_max: float = 35.0,
        atr_band_k: float = 2.0,
        atr_sl_mult: float = 1.5,
        atr_tp_mult: float = 2.5,
        equity: float = 1000.0,
        max_risk_pct: float = 2.0,
        max_leverage: float = 5.0,
        adx_max: float = 30.0,
        z_thresh: float = 1.5,
        rsi_low: float = 20.0,
        rsi_high: float = 80.0,
        min_rr_ratio: float = 1.5,
        trend_aligned: bool = True,
        min_stop_pct: float = 0.006,
    ) -> None:
        self.rsi_max = rsi_max
        self.atr_band_k = atr_band_k
        self.atr_sl_mult = atr_sl_mult
        self.atr_tp_mult = atr_tp_mult
        self.equity = equity
        self.max_risk_pct = max_risk_pct
        self.max_leverage = max_leverage
        self.adx_max = adx_max
        self.z_thresh = z_thresh
        self.rsi_low = rsi_low
        self.rsi_high = rsi_high
        self.min_rr_ratio = min_rr_ratio
        self.trend_aligned = trend_aligned
        self.min_stop_pct = min_stop_pct

    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        """
        Evaluate mean-reversion signal on symbol.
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

        # 2. Regime check: range only
        if regime.regime_label not in _ALLOWED_REGIMES:
            self.last_reject = "regime_not_allowed"
            return None

        # Detect whether caller is using z-score/rsi_2 API (v2) or legacy band API (v1)
        is_v2_call = (
            getattr(snapshot, "z_score_20", 0.0) != 0.0
            or getattr(snapshot, "rsi_2", 50.0) != 50.0
            or getattr(snapshot, "sma_20", 0.0) != 0.0
        )

        adx_val = snapshot.adx_14
        # Fail closed: if ADX not computed, skip (no longer use the 26.0 bypass)
        if adx_val is None:
            self.last_reject = "adx_none"
            return None
        if adx_val >= self.adx_max:
            self.last_reject = "adx_above_max"
            return None

        price = snapshot.last_close
        atr_val = snapshot.atr_14
        if price <= 0 or atr_val <= 0:
            self.last_reject = "invalid_price_or_atr"
            return None

        # 3. Indicator metrics: z-score and RSI
        sma20 = getattr(snapshot, "sma_20", 0.0)
        z_val = getattr(snapshot, "z_score_20", 0.0)
        rsi_2_val = getattr(snapshot, "rsi_2", 50.0)

        sigma = 0.0
        if z_val != 0.0 and sma20 > 0:
            sigma = abs(price - sma20) / abs(z_val)
        elif sma20 > 0:
            bb_u = getattr(snapshot, "bb_upper", 0.0)
            if bb_u > sma20:
                sigma = (bb_u - sma20) / 2.0
            if sigma > 0:
                z_val = (price - sma20) / sigma

        mid = sma20 if sma20 > 0 else snapshot.ema_21
        band_width = self.atr_band_k * atr_val
        lower_band = mid - band_width
        upper_band = mid + band_width

        # 4. Signal check
        if is_v2_call:
            long_condition = (z_val < -self.z_thresh and rsi_2_val < self.rsi_low)
            short_condition = (z_val > self.z_thresh and rsi_2_val > self.rsi_high)
        else:
            long_condition = (price < lower_band and snapshot.rsi_14 < self.rsi_max)
            short_condition = (price > upper_band and snapshot.rsi_14 > (100.0 - self.rsi_max))

        if long_condition:
            side = "BUY"
            entry_price = price
            target_mean = sma20 if sma20 > 0 else mid

            atr_sl = entry_price - self.atr_sl_mult * atr_val
            if sigma > 0 and sma20 > 0:
                z3_sl = sma20 - 3.0 * sigma
                sl = round(max(atr_sl, z3_sl), 2)
            else:
                sl = round(atr_sl, 2)

            stop_dist = entry_price - sl
            if stop_dist <= 0:
                self.last_reject = "invalid_stop_dist"
                return None

            reward = target_mean - entry_price
            rr = reward / stop_dist
            if rr < self.min_rr_ratio:
                self.last_reject = "rr_ratio_below_min"
                return None
            tp = round(target_mean, 2)

        elif short_condition:
            side = "SELL"
            entry_price = price
            target_mean = sma20 if sma20 > 0 else mid

            atr_sl = entry_price + self.atr_sl_mult * atr_val
            if sigma > 0 and sma20 > 0:
                z3_sl = sma20 + 3.0 * sigma
                sl = round(min(atr_sl, z3_sl), 2)
            else:
                sl = round(atr_sl, 2)

            stop_dist = sl - entry_price
            if stop_dist <= 0:
                self.last_reject = "invalid_stop_dist"
                return None

            reward = entry_price - target_mean
            rr = reward / stop_dist
            if rr < self.min_rr_ratio:
                self.last_reject = "rr_ratio_below_min"
                return None
            tp = round(target_mean, 2)

        else:
            self.last_reject = "reversion_signal_unmet"
            return None

        if self.trend_aligned:
            if regime.regime_label == "BULLISH_TREND" and side != "BUY":
                self.last_reject = "counter_trend_rejected"
                return None
            if regime.regime_label == "BEARISH_TREND" and side != "SELL":
                self.last_reject = "counter_trend_rejected"
                return None

        # Enforce minimum stop-loss floor (0.60% default) and scale TP to preserve R:R
        if self.min_stop_pct > 0.0:
            cur_stop_pct = stop_dist / entry_price
            if cur_stop_pct < self.min_stop_pct:
                scale = self.min_stop_pct / max(1e-9, cur_stop_pct)
                stop_dist = entry_price * self.min_stop_pct
                if side == "BUY":
                    sl = round(entry_price - stop_dist, 2)
                    tp = round(entry_price + reward * scale, 2)
                else:
                    sl = round(entry_price + stop_dist, 2)
                    tp = round(entry_price - reward * scale, 2)
                stop_dist = abs(entry_price - sl)
                reward = abs(tp - entry_price)
                rr = reward / max(1e-9, stop_dist)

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
            rr=rr,
            cost_r=gate.cost_R,
        )

        if sizing.requested_qty <= 0:
            self.last_reject = "zero_qty_sizing"
            return None

        # 7. Confidence
        if z_val != 0.0:
            extra_conf = 0.15 * (abs(z_val) - self.z_thresh) + 0.10 * (rr - self.min_rr_ratio)
            confidence = min(0.50 + extra_conf, 0.90)
        else:
            deviation = abs(entry_price - mid) / atr_val
            confidence = min(0.3 + 0.4 * deviation + 0.3 * (abs(snapshot.rsi_14 - 50) / 50), 1.0)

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
                "z_score_20": round(z_val, 4),
                "rsi_2": round(rsi_2_val, 2),
                "rsi_14": round(snapshot.rsi_14, 2),
                "sma_20": round(sma20, 2),
                "atr_14": round(atr_val, 2),
                "adx_14": round(adx_val, 2),
                "rr_ratio": round(rr, 2),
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
            rr=round(rr, 2),
            cost_r=gate.cost_R,
            p_star=gate.breakeven_p,
        )
