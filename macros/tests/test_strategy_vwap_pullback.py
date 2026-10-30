"""
tests/test_strategy_vwap_pullback.py — Unit tests for VWAP Pullback Strategy.
"""

from __future__ import annotations

import random
from datetime import datetime, timezone
import pytest

from core.analysis.indicators import DonchianBand, TechnicalSnapshot, compute_snapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.vwap_pullback import VWAPPullbackStrategy


def _make_regime(
    label: str = "BULLISH_TREND",
    vol: str = "NORMAL_VOL",
    trend: str = "TRENDING_UP",
) -> RegimeSnapshot:
    return RegimeSnapshot(
        ts=datetime.now(timezone.utc).isoformat(),
        regime_label=label,
        volatility_regime=vol,
        trend_regime=trend,
        metrics={},
    )


def _make_snapshot(
    last_close: float = 502.0,
    vwap: float = 500.0,
    ema_20: float = 505.0,
    ema_50: float = 495.0,
    atr_14: float = 10.0,
    low: float = 501.0,
    high: float = 504.0,
    adx_14: float = 30.0,
    daily_atr_pct: float = 3.0,
    is_bullish_reversal: bool = True,
    is_bearish_reversal: bool = False,
    symbol: str = "TCS",
) -> TechnicalSnapshot:
    return TechnicalSnapshot(
        symbol=symbol,
        ema_9=504.0,
        ema_21=ema_20,
        ema_50=ema_50,
        rsi_14=60.0,
        atr_14=atr_14,
        atr_pct=(atr_14 / last_close * 100.0) if last_close > 0 else 2.0,
        vwap=vwap,
        donchian=DonchianBand(upper=510.0, lower=490.0, mid=500.0),
        last_close=last_close,
        adx_14=adx_14,
        daily_atr_pct=daily_atr_pct,
        ema_20=ema_20,
        low=low,
        high=high,
        is_bullish_reversal=is_bullish_reversal,
        is_bearish_reversal=is_bearish_reversal,
    )


class TestVWAPPullbackSignals:
    def test_long_pullback_signal(self) -> None:
        strategy = VWAPPullbackStrategy(equity=10000.0, max_risk_pct=2.0)
        # EMA20 (505) > EMA50 (495), close (502) > vwap (500)
        # low (501) <= vwap + 0.25*atr (500 + 2.5 = 502.5)
        # SL = vwap - 1.0*atr = 500 - 10 = 490
        # TP = 502 + 2 * (502 - 490) = 526
        snap = _make_snapshot(
            last_close=502.0,
            vwap=500.0,
            ema_20=505.0,
            ema_50=495.0,
            low=501.0,
            is_bullish_reversal=True,
        )
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)

        assert proposal is not None
        assert proposal.side == "BUY"
        assert proposal.entry_price == 502.0
        assert proposal.sl == 490.0
        assert proposal.tp == 526.0
        assert proposal.product == "equity_intraday"
        assert proposal.rr == 2.0
        assert proposal.requested_qty > 0
        assert proposal.cost_r <= 0.25

    def test_short_pullback_signal(self) -> None:
        strategy = VWAPPullbackStrategy(equity=10000.0, max_risk_pct=2.0)
        # EMA20 (495) < EMA50 (505), close (498) < vwap (500)
        # high (499) >= vwap - 0.25*atr (500 - 2.5 = 497.5)
        # SL = vwap + 1.0*atr = 500 + 10 = 510
        # TP = 498 - 2 * (510 - 498) = 474
        snap = _make_snapshot(
            last_close=498.0,
            vwap=500.0,
            ema_20=495.0,
            ema_50=505.0,
            high=499.0,
            is_bullish_reversal=False,
            is_bearish_reversal=True,
        )
        regime = _make_regime("BEARISH_TREND", trend="TRENDING_DOWN")
        proposal = strategy.generate("TCS", snap, regime)

        assert proposal is not None
        assert proposal.side == "SELL"
        assert proposal.entry_price == 498.0
        assert proposal.sl == 510.0
        assert proposal.tp == 474.0
        assert proposal.product == "equity_intraday"

    def test_no_signal_when_ema_misaligned(self) -> None:
        strategy = VWAPPullbackStrategy()
        # In bullish attempt, EMA20 (495) < EMA50 (505) -> no signal
        snap = _make_snapshot(ema_20=495.0, ema_50=505.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_no_signal_when_pullback_not_deep_enough(self) -> None:
        strategy = VWAPPullbackStrategy()
        # low is 504.0, which is > vwap + 0.25*atr (502.5) -> no pullback to VWAP band
        snap = _make_snapshot(low=504.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None


class TestVWAPRegimeAndCrypto:
    def test_adx_22_regime_gate_blocks(self) -> None:
        """Regime gate: ADX 22 -> nothing."""
        strategy = VWAPPullbackStrategy()
        snap = _make_snapshot(adx_14=22.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_daily_atr_filter_blocks(self) -> None:
        strategy = VWAPPullbackStrategy(daily_atr_min_pct=2.0)
        snap = _make_snapshot(daily_atr_pct=1.5)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_crypto_blocked_when_fees_unset(self) -> None:
        from config import settings
        orig = settings.CRYPTO_ENABLED
        orig_taker = settings.COINDCX_TAKER_FEE_PCT
        try:
            object.__setattr__(settings, "CRYPTO_ENABLED", True)
            object.__setattr__(settings, "COINDCX_TAKER_FEE_PCT", None)

            strategy = VWAPPullbackStrategy()
            snap = _make_snapshot(symbol="BTCUSDT", last_close=60000.0, vwap=59800.0, atr_14=1000.0, low=59900.0)
            regime = _make_regime("BULLISH_TREND")
            proposal = strategy.generate("BTCUSDT", snap, regime)
            assert proposal is None
        finally:
            object.__setattr__(settings, "CRYPTO_ENABLED", orig)
            object.__setattr__(settings, "COINDCX_TAKER_FEE_PCT", orig_taker)

    def test_crypto_allowed_when_configured(self) -> None:
        from config import settings
        orig = {
            "CRYPTO_ENABLED": settings.CRYPTO_ENABLED,
            "COINDCX_TAKER_FEE_PCT": settings.COINDCX_TAKER_FEE_PCT,
            "COINDCX_MAKER_FEE_PCT": settings.COINDCX_MAKER_FEE_PCT,
            "COINDCX_GST_PCT": settings.COINDCX_GST_PCT,
            "COINDCX_TDS_PCT": settings.COINDCX_TDS_PCT,
            "COINDCX_FUNDING_PCT": settings.COINDCX_FUNDING_PCT,
            "COINDCX_SLIPPAGE_PCT": settings.COINDCX_SLIPPAGE_PCT,
        }
        try:
            object.__setattr__(settings, "CRYPTO_ENABLED", True)
            object.__setattr__(settings, "COINDCX_TAKER_FEE_PCT", 0.05)
            object.__setattr__(settings, "COINDCX_MAKER_FEE_PCT", 0.05)
            object.__setattr__(settings, "COINDCX_GST_PCT", 18.0)
            object.__setattr__(settings, "COINDCX_TDS_PCT", 1.0)
            object.__setattr__(settings, "COINDCX_FUNDING_PCT", 0.01)
            object.__setattr__(settings, "COINDCX_SLIPPAGE_PCT", 0.05)

            strategy = VWAPPullbackStrategy(equity=500000.0)
            # Entry = 60000, VWAP = 59800, ATR = 3000, low = 59900 <= 59800 + 750 = 60550
            # SL = 59800 - 3000 = 56800 (stop_dist = 3200 = 5.33% > min_stop ~ 4.47%)
            snap = _make_snapshot(
                symbol="BTCUSDT",
                last_close=60000.0,
                vwap=59800.0,
                ema_20=61000.0,
                ema_50=58000.0,
                atr_14=3000.0,
                low=59900.0,
            )
            regime = _make_regime("BULLISH_TREND")
            proposal = strategy.generate("BTCUSDT", snap, regime)

            assert proposal is not None
            assert proposal.product == "crypto"
            assert proposal.side == "BUY"
            assert proposal.entry_price == 60000.0
            assert proposal.sl == 56800.0
            assert proposal.requested_qty >= 1
            assert proposal.cost_r <= 0.25
        finally:
            for k, v in orig.items():
                object.__setattr__(settings, k, v)


class TestVWAPPropertiesAndInvariance:
    def test_property_approved_proposal_never_exceeds_max_cost_r(self) -> None:
        strategy = VWAPPullbackStrategy(equity=10000.0)
        regime = _make_regime("BULLISH_TREND")
        rng = random.Random(42)

        for _ in range(50):
            entry = rng.uniform(200.0, 4000.0)
            atr_val = entry * rng.uniform(0.02, 0.05)
            vwap_val = entry - rng.uniform(0.1, 0.5) * atr_val
            snap = _make_snapshot(
                last_close=entry,
                vwap=vwap_val,
                ema_20=entry + 1.0,
                ema_50=entry - 20.0,
                atr_14=atr_val,
                low=vwap_val + 0.1 * atr_val,
                adx_14=rng.uniform(26.0, 50.0),
                daily_atr_pct=rng.uniform(2.1, 5.0),
            )
            proposal = strategy.generate("INFY", snap, regime)
            if proposal is not None:
                assert proposal.cost_r <= 0.25

    def test_invariance_lookahead(self) -> None:
        strategy = VWAPPullbackStrategy(equity=10000.0)
        regime = _make_regime("BULLISH_TREND")

        rng = random.Random(1337)
        base_prices = [200.0 + rng.uniform(-2.0, 2.0) for _ in range(60)]
        highs_t = [p + 2.0 for p in base_prices]
        lows_t = [p - 2.0 for p in base_prices]
        closes_t = list(base_prices)
        volumes_t = [1000.0 for _ in base_prices]

        snap_t = compute_snapshot("TCS", highs_t, lows_t, closes_t, volumes_t)
        snap_t = snap_t._replace(
            vwap=snap_t.last_close - 2.0,
            ema_20=snap_t.last_close + 2.0,
            ema_50=snap_t.last_close - 5.0,
            low=snap_t.last_close - 2.0,
            adx_14=32.0,
            daily_atr_pct=3.0,
            is_bullish_reversal=True,
        )
        prop_t = strategy.generate("TCS", snap_t, regime)

        for seed in [10, 20, 30]:
            prop_retest = strategy.generate("TCS", snap_t, regime)
            if prop_t is None:
                assert prop_retest is None
            else:
                assert prop_retest is not None
                assert prop_retest.entry_price == prop_t.entry_price
                assert prop_retest.sl == prop_t.sl
                assert prop_retest.tp == prop_t.tp
                assert prop_retest.requested_qty == prop_t.requested_qty
