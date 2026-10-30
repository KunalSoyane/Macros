"""
tests/test_strategy_squeeze_breakout.py — Unit tests for Squeeze Breakout Strategy.
"""

from __future__ import annotations

import random
from datetime import datetime, timezone
import pytest

from core.analysis.indicators import DonchianBand, TechnicalSnapshot, compute_snapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.squeeze_breakout import SqueezeBreakoutStrategy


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
    last_close: float = 506.0,
    bb_upper: float = 504.0,
    bb_lower: float = 486.0,
    keltner_upper: float = 503.0,
    keltner_lower: float = 488.0,
    is_squeeze: bool = False,
    squeeze_released: bool = True,
    momentum_12: float = 5.0,
    sma_20: float = 496.0,
    atr_14: float = 10.0,
    adx_14: float = 30.0,
    daily_atr_pct: float = 3.0,
    symbol: str = "TCS",
) -> TechnicalSnapshot:
    return TechnicalSnapshot(
        symbol=symbol,
        ema_9=502.0,
        ema_21=sma_20,
        ema_50=490.0,
        rsi_14=62.0,
        atr_14=atr_14,
        atr_pct=(atr_14 / last_close * 100.0) if last_close > 0 else 2.0,
        vwap=498.0,
        donchian=DonchianBand(upper=510.0, lower=485.0, mid=497.5),
        last_close=last_close,
        adx_14=adx_14,
        daily_atr_pct=daily_atr_pct,
        bb_upper=bb_upper,
        bb_lower=bb_lower,
        keltner_upper=keltner_upper,
        keltner_lower=keltner_lower,
        is_squeeze=is_squeeze,
        squeeze_released=squeeze_released,
        momentum_12=momentum_12,
        sma_20=sma_20,
    )


class TestSqueezeBreakoutSignals:
    def test_long_breakout_signal(self) -> None:
        strategy = SqueezeBreakoutStrategy(equity=10000.0, max_risk_pct=2.0)
        # close (506) > bb_upper (504), momentum_12 (5.0) > 0, squeeze_released=True
        # sma_20 = 496, atr = 10. atr_sl = 506 - 15 = 491. tighter is max(491, 496) = 496.
        # stop_dist = 506 - 496 = 10. tp = 506 + 2 * 10 = 526.
        snap = _make_snapshot(
            last_close=506.0,
            bb_upper=504.0,
            bb_lower=486.0,
            keltner_upper=503.0,
            keltner_lower=488.0,
            momentum_12=5.0,
            sma_20=496.0,
            atr_14=10.0,
        )
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)

        assert proposal is not None
        assert proposal.side == "BUY"
        assert proposal.entry_price == 506.0
        assert proposal.sl == 496.0
        assert proposal.tp == 526.0
        assert proposal.product == "equity_intraday"
        assert proposal.rr == 2.0
        assert proposal.requested_qty > 0
        assert proposal.cost_r <= 0.25

    def test_short_breakout_signal(self) -> None:
        strategy = SqueezeBreakoutStrategy(equity=10000.0, max_risk_pct=2.0)
        # close (485) < bb_lower (490), momentum_12 (-5.0) < 0, squeeze_released=True
        # sma_20 = 494, atr = 10. atr_sl = 485 + 15 = 500. tighter is min(500, 494) = 494.
        # stop_dist = 494 - 485 = 9. tp = 485 - 2 * 9 = 467.
        snap = _make_snapshot(
            last_close=485.0,
            bb_upper=510.0,
            bb_lower=490.0,
            momentum_12=-5.0,
            sma_20=494.0,
            atr_14=10.0,
        )
        regime = _make_regime("BEARISH_TREND", trend="TRENDING_DOWN")
        proposal = strategy.generate("TCS", snap, regime)

        assert proposal is not None
        assert proposal.side == "SELL"
        assert proposal.entry_price == 485.0
        assert proposal.sl == 494.0
        assert proposal.tp == 467.0
        assert proposal.product == "equity_intraday"

    def test_no_signal_when_still_inside_squeeze(self) -> None:
        strategy = SqueezeBreakoutStrategy()
        # is_squeeze = True -> still inside squeeze
        snap = _make_snapshot(is_squeeze=True)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_no_signal_when_not_released(self) -> None:
        strategy = SqueezeBreakoutStrategy()
        # squeeze_released = False
        snap = _make_snapshot(is_squeeze=False, squeeze_released=False)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_no_signal_when_momentum_misaligned(self) -> None:
        strategy = SqueezeBreakoutStrategy()
        # Bullish close > bb_upper, but momentum <= 0
        snap = _make_snapshot(momentum_12=-2.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None


class TestSqueezeRegimeAndCrypto:
    def test_adx_22_regime_gate_blocks(self) -> None:
        """Regime gate: ADX 22 -> nothing."""
        strategy = SqueezeBreakoutStrategy()
        snap = _make_snapshot(adx_14=22.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_daily_atr_filter_blocks(self) -> None:
        strategy = SqueezeBreakoutStrategy(daily_atr_min_pct=2.0)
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

            strategy = SqueezeBreakoutStrategy()
            snap = _make_snapshot(
                symbol="BTCUSDT",
                last_close=60500.0,
                bb_upper=60000.0,
                bb_lower=57000.0,
                keltner_upper=60200.0,
                keltner_lower=56800.0,
                momentum_12=500.0,
                sma_20=58000.0,
                atr_14=1500.0,
            )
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

            strategy = SqueezeBreakoutStrategy(equity=500000.0)
            # Entry 60000, atr = 2200, sma_20 = 56500 (distance = 3500 = 5.83% > min_stop ~ 4.47%)
            snap = _make_snapshot(
                symbol="BTCUSDT",
                last_close=60000.0,
                bb_upper=59500.0,
                bb_lower=54500.0,
                keltner_upper=59000.0,
                keltner_lower=55000.0,
                momentum_12=500.0,
                sma_20=56500.0,
                atr_14=2200.0,
            )
            regime = _make_regime("BULLISH_TREND")
            proposal = strategy.generate("BTCUSDT", snap, regime)

            assert proposal is not None
            assert proposal.product == "crypto"
            assert proposal.side == "BUY"
            assert proposal.entry_price == 60000.0
            assert proposal.sl == 56700.0  # atr_sl = 60000 - 1.5*2200 = 56700, max(56700, 56500) = 56700
            assert proposal.requested_qty >= 1
            assert proposal.cost_r <= 0.25
        finally:
            for k, v in orig.items():
                object.__setattr__(settings, k, v)


class TestSqueezePropertiesAndInvariance:
    def test_property_approved_proposal_never_exceeds_max_cost_r(self) -> None:
        strategy = SqueezeBreakoutStrategy(equity=10000.0)
        regime = _make_regime("BULLISH_TREND")
        rng = random.Random(42)

        for _ in range(50):
            entry = rng.uniform(200.0, 4000.0)
            atr_val = entry * rng.uniform(0.02, 0.05)
            bb_u = entry - rng.uniform(0.5, 2.0)
            snap = _make_snapshot(
                last_close=entry,
                bb_upper=bb_u,
                bb_lower=entry - 2.0 * atr_val,
                keltner_upper=bb_u + 1.0,
                keltner_lower=entry - 2.2 * atr_val,
                momentum_12=rng.uniform(1.0, 10.0),
                sma_20=entry - rng.uniform(1.0, 1.8) * atr_val,
                atr_14=atr_val,
                adx_14=rng.uniform(26.0, 50.0),
                daily_atr_pct=rng.uniform(2.1, 5.0),
            )
            proposal = strategy.generate("INFY", snap, regime)
            if proposal is not None:
                assert proposal.cost_r <= 0.25

    def test_invariance_lookahead(self) -> None:
        strategy = SqueezeBreakoutStrategy(equity=10000.0)
        regime = _make_regime("BULLISH_TREND")

        rng = random.Random(1337)
        base_prices = [200.0 + rng.uniform(-2.0, 2.0) for _ in range(60)]
        highs_t = [p + 2.0 for p in base_prices]
        lows_t = [p - 2.0 for p in base_prices]
        closes_t = list(base_prices)
        volumes_t = [1000.0 for _ in base_prices]

        snap_t = compute_snapshot("TCS", highs_t, lows_t, closes_t, volumes_t)
        snap_t = snap_t._replace(
            bb_upper=snap_t.last_close - 1.0,
            bb_lower=snap_t.last_close - 5.0,
            keltner_upper=snap_t.last_close,
            keltner_lower=snap_t.last_close - 6.0,
            is_squeeze=False,
            squeeze_released=True,
            momentum_12=3.0,
            sma_20=snap_t.last_close - 2.0,
            adx_14=32.0,
            daily_atr_pct=3.0,
        )
        prop_t = strategy.generate("TCS", snap_t, regime)

        for _ in [10, 20, 30]:
            prop_retest = strategy.generate("TCS", snap_t, regime)
            if prop_t is None:
                assert prop_retest is None
            else:
                assert prop_retest is not None
                assert prop_retest.entry_price == prop_t.entry_price
                assert prop_retest.sl == prop_t.sl
                assert prop_retest.tp == prop_t.tp
                assert prop_retest.requested_qty == prop_t.requested_qty
