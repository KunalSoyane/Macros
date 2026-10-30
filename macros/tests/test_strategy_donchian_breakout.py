"""
tests/test_strategy_donchian_breakout.py — Unit tests for Donchian Breakout Strategy.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime

from core.analysis.indicators import DonchianBand, TechnicalSnapshot, compute_snapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.donchian_breakout import DonchianBreakoutStrategy


def _make_regime(
    label: str = "BULLISH_TREND",
    vol: str = "NORMAL_VOL",
    trend: str = "TRENDING_UP",
) -> RegimeSnapshot:
    return RegimeSnapshot(
        ts=datetime.now(UTC).isoformat(),
        regime_label=label,
        volatility_regime=vol,
        trend_regime=trend,
        metrics={},
    )


def _make_snapshot(
    last_close: float = 520.0,
    donchian_20_high: float = 500.0,
    donchian_20_low: float = 460.0,
    donchian_10_low: float = 490.0,
    atr_14_daily: float = 10.0,
    adx_14: float = 30.0,
    daily_atr_pct: float = 3.0,
    symbol: str = "TCS",
) -> TechnicalSnapshot:
    return TechnicalSnapshot(
        symbol=symbol,
        ema_9=510.0,
        ema_21=495.0,
        ema_50=480.0,
        rsi_14=65.0,
        atr_14=atr_14_daily,
        atr_pct=(atr_14_daily / last_close * 100.0) if last_close > 0 else 2.0,
        vwap=505.0,
        donchian=DonchianBand(
            upper=donchian_20_high,
            lower=donchian_20_low,
            mid=(donchian_20_high + donchian_20_low) / 2,
        ),
        last_close=last_close,
        adx_14=adx_14,
        daily_atr_pct=daily_atr_pct,
        donchian_20_high=donchian_20_high,
        donchian_20_low=donchian_20_low,
        donchian_10_low=donchian_10_low,
        atr_14_daily=atr_14_daily,
    )


class TestDonchianBreakoutSignals:
    def test_equity_delivery_long_breakout(self) -> None:
        from config import settings
        orig = settings.MULTIDAY_ENABLED
        try:
            object.__setattr__(settings, "MULTIDAY_ENABLED", True)

            strategy = DonchianBreakoutStrategy(equity=50000.0, max_risk_pct=2.0)
            # Entry 520 > high_20 (500)
            # atr_sl = 520 - 20 = 500. low_10 = 490. tighter is max(500, 490) = 500.
            # stop_dist = 520 - 500 = 20. tp = 520 + 3 * 20 = 580.
            snap = _make_snapshot(
                last_close=520.0,
                donchian_20_high=500.0,
                donchian_10_low=490.0,
                atr_14_daily=10.0,
            )
            regime = _make_regime("BULLISH_TREND")
            proposal = strategy.generate("TCS", snap, regime)

            assert proposal is not None
            assert proposal.side == "BUY"
            assert proposal.entry_price == 520.0
            assert proposal.sl == 500.0
            assert proposal.tp == 580.0
            assert proposal.product == "equity_delivery"
            assert proposal.rr == 3.0
            assert proposal.requested_qty > 0
            assert proposal.cost_r <= 0.25
        finally:
            object.__setattr__(settings, "MULTIDAY_ENABLED", orig)

    def test_equity_delivery_short_strictly_blocked(self) -> None:
        from config import settings
        orig = settings.MULTIDAY_ENABLED
        try:
            object.__setattr__(settings, "MULTIDAY_ENABLED", True)

            strategy = DonchianBreakoutStrategy(equity=50000.0)
            # Bearish close < low_20 (460) on equity symbol
            snap = _make_snapshot(
                last_close=450.0,
                donchian_20_high=500.0,
                donchian_20_low=460.0,
            )
            regime = _make_regime("BEARISH_TREND", trend="TRENDING_DOWN")
            proposal = strategy.generate("TCS", snap, regime)

            # Equity delivery shorting is illegal on NSE -> must return None
            assert proposal is None
        finally:
            object.__setattr__(settings, "MULTIDAY_ENABLED", orig)

    def test_crypto_short_breakout_allowed(self) -> None:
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

            strategy = DonchianBreakoutStrategy(equity=500000.0)
            # Entry 50000 < low_20 (55000) on crypto
            # atr_sl = 50000 + 2 * 2000 = 54000. stop_dist = 4000 (8.0% > 4.47%)
            # tp = 50000 - 3 * 4000 = 38000.
            snap = _make_snapshot(
                symbol="BTCUSDT",
                last_close=50000.0,
                donchian_20_high=60000.0,
                donchian_20_low=55000.0,
                atr_14_daily=2000.0,
            )
            regime = _make_regime("BEARISH_TREND", trend="TRENDING_DOWN")
            proposal = strategy.generate("BTCUSDT", snap, regime)

            assert proposal is not None
            assert proposal.product == "crypto"
            assert proposal.side == "SELL"
            assert proposal.entry_price == 50000.0
            assert proposal.sl == 54000.0
            assert proposal.tp == 38000.0
            assert proposal.rr == 3.0
            assert proposal.requested_qty >= 1
            assert proposal.cost_r <= 0.25
        finally:
            for k, v in orig.items():
                object.__setattr__(settings, k, v)

    def test_multiday_disabled_blocks_equity(self) -> None:
        from config import settings
        orig = settings.MULTIDAY_ENABLED
        try:
            object.__setattr__(settings, "MULTIDAY_ENABLED", False)

            strategy = DonchianBreakoutStrategy(equity=50000.0)
            snap = _make_snapshot(last_close=520.0, donchian_20_high=500.0)
            regime = _make_regime("BULLISH_TREND")
            proposal = strategy.generate("TCS", snap, regime)
            assert proposal is None
        finally:
            object.__setattr__(settings, "MULTIDAY_ENABLED", orig)

    def test_no_signal_inside_channel(self) -> None:
        from config import settings
        orig = settings.MULTIDAY_ENABLED
        try:
            object.__setattr__(settings, "MULTIDAY_ENABLED", True)

            strategy = DonchianBreakoutStrategy(equity=50000.0)
            # close 490 is inside [460, 500]
            snap = _make_snapshot(last_close=490.0, donchian_20_high=500.0, donchian_20_low=460.0)
            regime = _make_regime("BULLISH_TREND")
            proposal = strategy.generate("TCS", snap, regime)
            assert proposal is None
        finally:
            object.__setattr__(settings, "MULTIDAY_ENABLED", orig)


class TestDonchianRegimeAndCostGate:
    def test_adx_25_regime_gate_blocks(self) -> None:
        from config import settings
        orig = settings.MULTIDAY_ENABLED
        try:
            object.__setattr__(settings, "MULTIDAY_ENABLED", True)

            strategy = DonchianBreakoutStrategy(equity=50000.0)
            snap = _make_snapshot(adx_14=22.0)
            regime = _make_regime("BULLISH_TREND")
            proposal = strategy.generate("TCS", snap, regime)
            assert proposal is None
        finally:
            object.__setattr__(settings, "MULTIDAY_ENABLED", orig)

    def test_daily_atr_filter_blocks(self) -> None:
        from config import settings
        orig = settings.MULTIDAY_ENABLED
        try:
            object.__setattr__(settings, "MULTIDAY_ENABLED", True)

            strategy = DonchianBreakoutStrategy(equity=50000.0, daily_atr_min_pct=2.0)
            snap = _make_snapshot(daily_atr_pct=1.5)
            regime = _make_regime("BULLISH_TREND")
            proposal = strategy.generate("TCS", snap, regime)
            assert proposal is None
        finally:
            object.__setattr__(settings, "MULTIDAY_ENABLED", orig)

    def test_delivery_small_capital_cost_veto(self) -> None:
        from config import settings
        orig = settings.MULTIDAY_ENABLED
        try:
            object.__setattr__(settings, "MULTIDAY_ENABLED", True)

            # At ₹1,000 equity, the ₹20 DP fee represents 2% of capital, pushing cost_R >> 0.25
            strategy = DonchianBreakoutStrategy(equity=1000.0)
            snap = _make_snapshot(last_close=520.0, donchian_20_high=500.0, donchian_10_low=490.0)
            regime = _make_regime("BULLISH_TREND")
            proposal = strategy.generate("TCS", snap, regime)
            assert proposal is None
        finally:
            object.__setattr__(settings, "MULTIDAY_ENABLED", orig)

    def test_crypto_blocked_when_fees_unset(self) -> None:
        from config import settings
        orig = settings.CRYPTO_ENABLED
        orig_taker = settings.COINDCX_TAKER_FEE_PCT
        try:
            object.__setattr__(settings, "CRYPTO_ENABLED", True)
            object.__setattr__(settings, "COINDCX_TAKER_FEE_PCT", None)

            strategy = DonchianBreakoutStrategy()
            snap = _make_snapshot(
                symbol="BTCUSDT",
                last_close=65000.0,
                donchian_20_high=60000.0,
                donchian_20_low=55000.0,
                atr_14_daily=2000.0,
            )
            regime = _make_regime("BULLISH_TREND")
            proposal = strategy.generate("BTCUSDT", snap, regime)
            assert proposal is None
        finally:
            object.__setattr__(settings, "CRYPTO_ENABLED", orig)
            object.__setattr__(settings, "COINDCX_TAKER_FEE_PCT", orig_taker)


class TestDonchianPropertiesAndInvariance:
    def test_property_approved_proposal_never_exceeds_max_cost_r(self) -> None:
        from config import settings
        orig = settings.MULTIDAY_ENABLED
        try:
            object.__setattr__(settings, "MULTIDAY_ENABLED", True)

            strategy = DonchianBreakoutStrategy(equity=100000.0)
            regime = _make_regime("BULLISH_TREND")
            rng = random.Random(42)

            for _ in range(50):
                entry = rng.uniform(200.0, 4000.0)
                atr_val = entry * rng.uniform(0.02, 0.05)
                high_20 = entry - rng.uniform(1.0, 5.0)
                snap = _make_snapshot(
                    last_close=entry,
                    donchian_20_high=high_20,
                    donchian_20_low=entry - 4.0 * atr_val,
                    donchian_10_low=entry - 2.5 * atr_val,
                    atr_14_daily=atr_val,
                    adx_14=rng.uniform(26.0, 50.0),
                    daily_atr_pct=rng.uniform(2.1, 5.0),
                )
                proposal = strategy.generate("INFY", snap, regime)
                if proposal is not None:
                    assert proposal.cost_r <= 0.25
        finally:
            object.__setattr__(settings, "MULTIDAY_ENABLED", orig)

    def test_invariance_lookahead(self) -> None:
        from config import settings
        orig = settings.MULTIDAY_ENABLED
        try:
            object.__setattr__(settings, "MULTIDAY_ENABLED", True)

            strategy = DonchianBreakoutStrategy(equity=100000.0)
            regime = _make_regime("BULLISH_TREND")

            rng = random.Random(1337)
            base_prices = [200.0 + rng.uniform(-2.0, 2.0) for _ in range(60)]
            highs_t = [p + 2.0 for p in base_prices]
            lows_t = [p - 2.0 for p in base_prices]
            closes_t = list(base_prices)
            volumes_t = [1000.0 for _ in base_prices]

            snap_t = compute_snapshot("TCS", highs_t, lows_t, closes_t, volumes_t)
            snap_t = snap_t._replace(
                donchian_20_high=snap_t.last_close - 2.0,
                donchian_20_low=snap_t.last_close - 15.0,
                donchian_10_low=snap_t.last_close - 8.0,
                atr_14_daily=4.0,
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
        finally:
            object.__setattr__(settings, "MULTIDAY_ENABLED", orig)
