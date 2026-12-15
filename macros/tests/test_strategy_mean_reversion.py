"""
tests/test_strategy_mean_reversion.py — Unit tests for Mean Reversion Strategy.
"""

from __future__ import annotations

import random
from datetime import datetime, timezone
import pytest

from core.analysis.indicators import DonchianBand, TechnicalSnapshot, compute_snapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.mean_reversion import MeanReversionStrategy


def _make_regime(
    label: str = "CHOPPY_RANGE",
    vol: str = "NORMAL_VOL",
    trend: str = "RANGING",
) -> RegimeSnapshot:
    return RegimeSnapshot(
        ts=datetime.now(timezone.utc).isoformat(),
        regime_label=label,
        volatility_regime=vol,
        trend_regime=trend,
        metrics={},
    )


def _make_snapshot(
    last_close: float = 100.0,
    sma_20: float = 110.0,
    z_score_20: float = -2.5,
    rsi_2: float = 8.0,
    atr_14: float = 3.0,
    adx_14: float = 15.0,
    daily_atr_pct: float = 3.0,
    symbol: str = "TCS",
) -> TechnicalSnapshot:
    return TechnicalSnapshot(
        symbol=symbol,
        ema_9=102.0,
        ema_21=sma_20,
        ema_50=112.0,
        rsi_14=25.0,
        atr_14=atr_14,
        atr_pct=(atr_14 / last_close * 100.0) if last_close > 0 else 2.0,
        vwap=105.0,
        donchian=DonchianBand(upper=115.0, lower=95.0, mid=105.0),
        last_close=last_close,
        adx_14=adx_14,
        daily_atr_pct=daily_atr_pct,
        sma_20=sma_20,
        z_score_20=z_score_20,
        rsi_2=rsi_2,
    )


class TestMeanReversionSignals:
    def test_long_signal_z_and_rsi(self) -> None:
        strategy = MeanReversionStrategy(equity=10000.0, max_risk_pct=2.0)
        # Entry 100, SMA20 110, z = -2.5, rsi_2 = 8.0, atr = 3.0
        # sigma = |100 - 110| / 2.5 = 4.0
        # z=-3 stop = 110 - 12 = 98.0. atr_sl = 100 - 4.5 = 95.5. max(95.5, 98.0) = 98.0.
        # stop_dist = 100 - 98 = 2.0 (2% > 1.10% min stop). target = 110. reward = 10.0. rr = 5.0 >= 1.5.
        snap = _make_snapshot(
            last_close=100.0,
            sma_20=110.0,
            z_score_20=-2.5,
            rsi_2=8.0,
            atr_14=3.0,
            adx_14=15.0,
        )
        regime = _make_regime("CHOPPY_RANGE")
        proposal = strategy.generate("TCS", snap, regime)

        assert proposal is not None
        assert proposal.side == "BUY"
        assert proposal.entry_price == 100.0
        assert proposal.sl == 98.0
        assert proposal.tp == 110.0
        assert proposal.product == "equity_intraday"
        assert proposal.rr >= 1.5
        assert proposal.requested_qty > 0
        assert proposal.cost_r <= 0.25

    def test_short_signal_z_and_rsi(self) -> None:
        strategy = MeanReversionStrategy(equity=10000.0, max_risk_pct=2.0)
        # Entry 100, SMA20 90, z = 2.5, rsi_2 = 92.0, atr = 3.0
        # sigma = |100 - 90| / 2.5 = 4.0
        # z=+3 stop = 90 + 12 = 102.0. atr_sl = 100 + 4.5 = 104.5. min(104.5, 102.0) = 102.0.
        # stop_dist = 102 - 100 = 2.0 (2% > 1.10% min stop). target = 90. reward = 10.0. rr = 5.0 >= 1.5.
        snap = _make_snapshot(
            last_close=100.0,
            sma_20=90.0,
            z_score_20=2.5,
            rsi_2=92.0,
            atr_14=3.0,
            adx_14=16.0,
        )
        regime = _make_regime("CHOPPY_RANGE")
        proposal = strategy.generate("TCS", snap, regime)

        assert proposal is not None
        assert proposal.side == "SELL"
        assert proposal.entry_price == 100.0
        assert proposal.sl == 102.0
        assert proposal.tp == 90.0
        assert proposal.product == "equity_intraday"
        assert proposal.rr >= 1.5

    def test_insufficient_rr_ratio_rejected(self) -> None:
        strategy = MeanReversionStrategy()
        # Entry 100, SMA20 102 (reward = 2.0). SL = 98.0 (stop_dist = 2.0).
        # rr = 2.0 / 2.0 = 1.0 < 1.5 -> emit nothing!
        snap = _make_snapshot(
            last_close=100.0,
            sma_20=102.0,
            z_score_20=-2.5,
            rsi_2=8.0,
            atr_14=3.0,
        )
        regime = _make_regime("CHOPPY_RANGE")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_z_not_extreme_enough_blocks(self) -> None:
        strategy = MeanReversionStrategy()
        # z = -1.2 is inside [-1.5, 1.5]
        snap = _make_snapshot(z_score_20=-1.2, rsi_2=5.0)
        regime = _make_regime("CHOPPY_RANGE")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_rsi_not_extreme_enough_blocks(self) -> None:
        strategy = MeanReversionStrategy()
        # rsi_2 = 25.0 (> 20.0)
        snap = _make_snapshot(z_score_20=-2.5, rsi_2=25.0)
        regime = _make_regime("CHOPPY_RANGE")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None


class TestMeanReversionRegimeAndCrypto:
    def test_adx_30_regime_gate_blocks(self) -> None:
        """Regime gate: ADX >= 30.0 -> nothing."""
        strategy = MeanReversionStrategy()
        snap = _make_snapshot(adx_14=32.0)
        regime = _make_regime("CHOPPY_RANGE")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_disallowed_and_counter_trend_regimes_blocked(self) -> None:
        strategy = MeanReversionStrategy(equity=25000.0)
        # Disallowed volatility/risk-off regimes
        snap_long = _make_snapshot(adx_14=15.0)
        for bad_regime in ["HIGH_VOLATILITY", "RISK_OFF"]:
            assert strategy.generate("TCS", snap_long, _make_regime(bad_regime)) is None

        # Trend-aligned: BUY blocked in BEARISH_TREND, SELL blocked in BULLISH_TREND
        assert strategy.generate("TCS", snap_long, _make_regime("BEARISH_TREND")) is None
        assert strategy.generate("TCS", snap_long, _make_regime("BULLISH_TREND")) is not None

        snap_short = _make_snapshot(last_close=100.0, sma_20=90.0, z_score_20=2.5, rsi_2=92.0, adx_14=15.0)
        assert strategy.generate("TCS", snap_short, _make_regime("BULLISH_TREND")) is None
        assert strategy.generate("TCS", snap_short, _make_regime("BEARISH_TREND")) is not None

    def test_crypto_blocked_when_fees_unset(self) -> None:
        from config import settings
        orig = settings.CRYPTO_ENABLED
        orig_taker = settings.COINDCX_TAKER_FEE_PCT
        try:
            object.__setattr__(settings, "CRYPTO_ENABLED", True)
            object.__setattr__(settings, "COINDCX_TAKER_FEE_PCT", None)

            strategy = MeanReversionStrategy()
            snap = _make_snapshot(
                symbol="BTCUSDT",
                last_close=50000.0,
                sma_20=75000.0,
                z_score_20=-2.5,
                rsi_2=8.0,
                atr_14=3000.0,
            )
            regime = _make_regime("CHOPPY_RANGE")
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

            strategy = MeanReversionStrategy(equity=500000.0)
            # Entry 50000, SMA20 75000, z = -2.5, rsi_2 = 8.0, atr = 3000
            # sigma = 10000. z=-3 stop = 75000 - 30000 = 45000. atr_sl = 50000 - 4500 = 45500.
            # sl = max(45000, 45500) = 45500. stop_dist = 4500 (9.0% > 4.47%).
            # Target = 75000. reward = 25000. rr = 25000 / 4500 = 5.56 >= 1.5.
            snap = _make_snapshot(
                symbol="BTCUSDT",
                last_close=50000.0,
                sma_20=75000.0,
                z_score_20=-2.5,
                rsi_2=8.0,
                atr_14=3000.0,
                adx_14=14.0,
            )
            regime = _make_regime("CHOPPY_RANGE")
            proposal = strategy.generate("BTCUSDT", snap, regime)

            assert proposal is not None
            assert proposal.product == "crypto"
            assert proposal.side == "BUY"
            assert proposal.entry_price == 50000.0
            assert proposal.sl == 45500.0
            assert proposal.requested_qty >= 1
            assert proposal.cost_r <= 0.25
        finally:
            for k, v in orig.items():
                object.__setattr__(settings, k, v)


class TestMeanReversionPropertiesAndInvariance:
    def test_property_approved_proposal_never_exceeds_max_cost_r(self) -> None:
        strategy = MeanReversionStrategy(equity=10000.0)
        regime = _make_regime("CHOPPY_RANGE")
        rng = random.Random(42)

        for _ in range(50):
            entry = rng.uniform(200.0, 4000.0)
            atr_val = entry * rng.uniform(0.02, 0.05)
            # Ensure mean target provides >= 1.5R
            sma_val = entry + 2.0 * 1.5 * atr_val
            snap = _make_snapshot(
                last_close=entry,
                sma_20=sma_val,
                z_score_20=-2.5,
                rsi_2=rng.uniform(1.0, 9.0),
                atr_14=atr_val,
                adx_14=rng.uniform(10.0, 19.0),
                daily_atr_pct=rng.uniform(2.1, 5.0),
            )
            proposal = strategy.generate("INFY", snap, regime)
            if proposal is not None:
                assert proposal.cost_r <= 0.25

    def test_invariance_lookahead(self) -> None:
        strategy = MeanReversionStrategy(equity=10000.0)
        regime = _make_regime("CHOPPY_RANGE")

        rng = random.Random(1337)
        base_prices = [200.0 + rng.uniform(-2.0, 2.0) for _ in range(60)]
        highs_t = [p + 2.0 for p in base_prices]
        lows_t = [p - 2.0 for p in base_prices]
        closes_t = list(base_prices)
        volumes_t = [1000.0 for _ in base_prices]

        snap_t = compute_snapshot("TCS", highs_t, lows_t, closes_t, volumes_t)
        snap_t = snap_t._replace(
            sma_20=snap_t.last_close + 10.0,
            z_score_20=-2.5,
            rsi_2=8.0,
            adx_14=14.0,
            atr_14=2.0,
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
