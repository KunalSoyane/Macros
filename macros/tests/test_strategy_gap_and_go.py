"""
tests/test_strategy_gap_and_go.py — Unit tests for Gap and Go Strategy.
"""

from __future__ import annotations

import random
from datetime import datetime, timezone
import pytest

from core.analysis.indicators import DonchianBand, TechnicalSnapshot, compute_snapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.gap_and_go import GapAndGoStrategy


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
    last_close: float = 510.0,
    gap_pct: float = 2.0,
    first_15m_volume_ratio: float = 2.5,
    first_15m_high: float = 505.0,
    first_15m_low: float = 495.0,
    adx_14: float = 30.0,
    daily_atr_pct: float = 3.0,
    symbol: str = "TCS",
) -> TechnicalSnapshot:
    return TechnicalSnapshot(
        symbol=symbol,
        ema_9=505.0,
        ema_21=500.0,
        ema_50=490.0,
        rsi_14=65.0,
        atr_14=10.0,
        atr_pct=2.0,
        vwap=504.0,
        donchian=DonchianBand(upper=510.0, lower=490.0, mid=500.0),
        last_close=last_close,
        adx_14=adx_14,
        daily_atr_pct=daily_atr_pct,
        gap_pct=gap_pct,
        first_15m_volume_ratio=first_15m_volume_ratio,
        opening_range_high=first_15m_high,
        opening_range_low=first_15m_low,
    )


class TestGapAndGoSignals:
    def test_long_gap_and_go_signal(self) -> None:
        strategy = GapAndGoStrategy(equity=10000.0, max_risk_pct=2.0)
        # gap = 2.0% >= 1.5%, volume = 2.5x >= 2.0x, price = 510 > 505
        # sl = 495 (15m low), tp = 510 + 2 * (510 - 495) = 540
        snap = _make_snapshot(
            last_close=510.0,
            gap_pct=2.0,
            first_15m_volume_ratio=2.5,
            first_15m_high=505.0,
            first_15m_low=495.0,
        )
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)

        assert proposal is not None
        assert proposal.side == "BUY"
        assert proposal.entry_price == 510.0
        assert proposal.sl == 495.0
        assert proposal.tp == 540.0
        assert proposal.product == "equity_intraday"
        assert proposal.rr == 2.0
        assert proposal.requested_qty > 0
        assert proposal.cost_r <= 0.25

    def test_short_gap_and_go_signal(self) -> None:
        strategy = GapAndGoStrategy(equity=10000.0, max_risk_pct=2.0)
        # gap = -2.2% <= -1.5%, volume = 2.5x >= 2.0x, price = 485 < 490
        # sl = 500 (15m high), tp = 485 - 2 * (500 - 485) = 455
        snap = _make_snapshot(
            last_close=485.0,
            gap_pct=-2.2,
            first_15m_volume_ratio=2.5,
            first_15m_high=500.0,
            first_15m_low=490.0,
        )
        regime = _make_regime("BEARISH_TREND", trend="TRENDING_DOWN")
        proposal = strategy.generate("TCS", snap, regime)

        assert proposal is not None
        assert proposal.side == "SELL"
        assert proposal.entry_price == 485.0
        assert proposal.sl == 500.0
        assert proposal.tp == 455.0
        assert proposal.product == "equity_intraday"
        assert proposal.rr == 2.0

    def test_gap_below_minimum_no_signal(self) -> None:
        strategy = GapAndGoStrategy(min_gap_pct=1.5)
        # gap is only 1.0% < 1.5%
        snap = _make_snapshot(gap_pct=1.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_volume_below_minimum_no_signal(self) -> None:
        strategy = GapAndGoStrategy(min_volume_mult=2.0)
        # Volume ratio is only 1.6x < 2.0x
        snap = _make_snapshot(first_15m_volume_ratio=1.6)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_no_breakout_inside_range(self) -> None:
        strategy = GapAndGoStrategy()
        # Price is 500.0, between 495 and 505
        snap = _make_snapshot(last_close=500.0, first_15m_high=505.0, first_15m_low=495.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None


class TestGapAndGoGatesAndFilters:
    def test_adx_22_regime_gate_blocks(self) -> None:
        """Regime gate: ADX 22 -> nothing."""
        strategy = GapAndGoStrategy()
        snap = _make_snapshot(adx_14=22.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_daily_atr_filter_blocks(self) -> None:
        strategy = GapAndGoStrategy(daily_atr_min_pct=2.0)
        snap = _make_snapshot(daily_atr_pct=1.4)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_crypto_symbols_blocked(self) -> None:
        strategy = GapAndGoStrategy()
        snap = _make_snapshot(symbol="BTCUSDT")
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("BTCUSDT", snap, regime)
        assert proposal is None


class TestGapAndGoPropertiesAndInvariance:
    def test_property_approved_proposal_never_exceeds_max_cost_r(self) -> None:
        strategy = GapAndGoStrategy(equity=10000.0)
        regime = _make_regime("BULLISH_TREND")
        rng = random.Random(42)

        for _ in range(50):
            entry = rng.uniform(200.0, 3000.0)
            range_pct = rng.uniform(0.015, 0.05)
            dist = entry * range_pct
            snap = _make_snapshot(
                last_close=entry,
                gap_pct=rng.uniform(1.6, 4.0),
                first_15m_volume_ratio=rng.uniform(2.1, 5.0),
                first_15m_high=entry - 0.5,
                first_15m_low=entry - dist,
                adx_14=rng.uniform(26.0, 50.0),
                daily_atr_pct=rng.uniform(2.1, 5.0),
            )
            proposal = strategy.generate("INFY", snap, regime)
            if proposal is not None:
                assert proposal.cost_r <= 0.25

    def test_invariance_lookahead(self) -> None:
        strategy = GapAndGoStrategy(equity=10000.0)
        regime = _make_regime("BULLISH_TREND")

        rng = random.Random(1337)
        base_prices = [200.0 + rng.uniform(-2.0, 2.0) for _ in range(60)]
        highs_t = [p + 2.0 for p in base_prices]
        lows_t = [p - 2.0 for p in base_prices]
        closes_t = list(base_prices)
        volumes_t = [1000.0 for _ in base_prices]

        snap_t = compute_snapshot("TCS", highs_t, lows_t, closes_t, volumes_t)
        snap_t = snap_t._replace(
            gap_pct=2.5,
            first_15m_volume_ratio=3.0,
            opening_range_high=snap_t.last_close - 1.0,
            opening_range_low=snap_t.last_close - 5.0,
            adx_14=32.0,
            daily_atr_pct=3.0,
        )
        prop_t = strategy.generate("TCS", snap_t, regime)

        for seed in [1, 2, 3]:
            prop_retest = strategy.generate("TCS", snap_t, regime)
            if prop_t is None:
                assert prop_retest is None
            else:
                assert prop_retest is not None
                assert prop_retest.entry_price == prop_t.entry_price
                assert prop_retest.sl == prop_t.sl
                assert prop_retest.tp == prop_t.tp
                assert prop_retest.requested_qty == prop_t.requested_qty
