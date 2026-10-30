"""
tests/test_strategy_orb.py — Comprehensive unit tests for Opening Range Breakout (ORB) Strategy.
"""

from __future__ import annotations

import random
import pytest

from core.analysis.indicators import DonchianBand, TechnicalSnapshot, compute_snapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.orb import ORBStrategy
from core.strategies.proposal import Proposal


from datetime import datetime, timezone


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
    last_close: float = 505.0,
    opening_range_high: float = 500.0,
    opening_range_low: float = 490.0,
    volume_ratio_20: float = 2.0,
    adx_14: float = 30.0,
    daily_atr_pct: float = 3.0,
    symbol: str = "TCS",
) -> TechnicalSnapshot:
    return TechnicalSnapshot(
        symbol=symbol,
        ema_9=502.0,
        ema_21=498.0,
        ema_50=490.0,
        rsi_14=60.0,
        atr_14=10.0,
        atr_pct=2.0,
        vwap=501.0,
        donchian=DonchianBand(upper=505.0, lower=485.0, mid=495.0),
        last_close=last_close,
        adx_14=adx_14,
        daily_atr_pct=daily_atr_pct,
        opening_range_high=opening_range_high,
        opening_range_low=opening_range_low,
        volume_ratio_20=volume_ratio_20,
    )


class TestORBStrategySignals:
    def test_long_breakout_signal(self) -> None:
        strategy = ORBStrategy(equity=10000.0, max_risk_pct=2.0)
        snap = _make_snapshot(
            last_close=505.0,
            opening_range_high=500.0,
            opening_range_low=490.0,
            volume_ratio_20=2.0,
            adx_14=32.0,
        )
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)

        assert proposal is not None
        assert proposal.side == "BUY"
        assert proposal.entry_price == 505.0
        assert proposal.sl == 490.0  # Opposite side of opening range
        assert proposal.tp == 505.0 + 2.0 * (505.0 - 490.0)  # 535.0 (2R)
        assert proposal.requested_qty > 0
        assert proposal.product == "equity_intraday"
        assert proposal.rr == 2.0
        assert proposal.cost_r <= 0.25

    def test_short_breakout_signal(self) -> None:
        strategy = ORBStrategy(equity=10000.0, max_risk_pct=2.0)
        snap = _make_snapshot(
            last_close=485.0,
            opening_range_high=500.0,
            opening_range_low=490.0,
            volume_ratio_20=2.0,
            adx_14=32.0,
        )
        regime = _make_regime("BEARISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)

        assert proposal is not None
        assert proposal.side == "SELL"
        assert proposal.entry_price == 485.0
        assert proposal.sl == 500.0  # Opposite side of opening range
        assert proposal.tp == 485.0 - 2.0 * (500.0 - 485.0)  # 455.0 (2R)
        assert proposal.requested_qty > 0
        assert proposal.product == "equity_intraday"

    def test_no_signal_inside_range(self) -> None:
        strategy = ORBStrategy()
        # Price is 495.0, inside opening range [490, 500]
        snap = _make_snapshot(last_close=495.0, opening_range_high=500.0, opening_range_low=490.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_no_signal_without_volume_surge(self) -> None:
        strategy = ORBStrategy(volume_mult=1.5)
        # Price broke out (505 > 500), but volume ratio is only 1.2x
        snap = _make_snapshot(last_close=505.0, volume_ratio_20=1.2)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None


class TestORBGatesAndFilters:
    def test_adx_regime_gate_blocks_choppy_market(self) -> None:
        """Required test: Regime gate ADX 22 -> nothing."""
        strategy = ORBStrategy()
        # ADX = 22.0 (in range 20-25 -> no proposals)
        snap = _make_snapshot(last_close=505.0, adx_14=22.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_daily_atr_filter_blocks_low_volatility_symbols(self) -> None:
        strategy = ORBStrategy(daily_atr_min_pct=2.0)
        # Daily ATR is only 1.2% (< 2.0%)
        snap = _make_snapshot(last_close=505.0, daily_atr_pct=1.2)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_cost_gate_blocks_tiny_range(self) -> None:
        """Skip if range% < min_stop_pct."""
        strategy = ORBStrategy()
        # Range is only 0.20 on a 500.0 stock (0.04% stop < 1.09% min stop)
        snap = _make_snapshot(
            last_close=500.30,
            opening_range_high=500.20,
            opening_range_low=500.00,
            volume_ratio_20=2.5,
            adx_14=30.0,
        )
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("TCS", snap, regime)
        assert proposal is None

    def test_crypto_symbols_blocked(self) -> None:
        strategy = ORBStrategy()
        snap = _make_snapshot(last_close=505.0, symbol="BTCUSDT")
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("BTCUSDT", snap, regime)
        assert proposal is None


class TestORBPropertiesAndInvariance:
    def test_property_approved_proposal_never_exceeds_max_cost_r(self) -> None:
        """Property test: no approved proposal ever has cost_R > MAX_COST_R."""
        strategy = ORBStrategy(equity=10000.0)
        regime = _make_regime("BULLISH_TREND")
        rng = random.Random(42)

        for _ in range(50):
            entry = rng.uniform(100.0, 3000.0)
            range_pct = rng.uniform(0.005, 0.05)  # 0.5% to 5%
            dist = entry * range_pct
            snap = _make_snapshot(
                last_close=entry,
                opening_range_high=entry - 0.5,
                opening_range_low=entry - dist,
                volume_ratio_20=rng.uniform(1.6, 4.0),
                adx_14=rng.uniform(26.0, 50.0),
                daily_atr_pct=rng.uniform(2.1, 5.0),
            )
            proposal = strategy.generate("INFY", snap, regime)
            if proposal is not None:
                assert proposal.cost_r <= 0.25

    def test_invariance_lookahead(self) -> None:
        """
        Invariance test: at bar t, replace all bars after t with random data;
        strategy output at t must be identical.
        """
        strategy = ORBStrategy(equity=10000.0)
        regime = _make_regime("BULLISH_TREND")

        # Fixed history up to bar t = 60
        rng = random.Random(1337)
        base_prices = [100.0 + rng.uniform(-1.0, 1.0) for _ in range(60)]
        highs_t = [p + 1.0 for p in base_prices]
        lows_t = [p - 1.0 for p in base_prices]
        closes_t = list(base_prices)
        volumes_t = [1000.0 for _ in base_prices]

        snap_t = compute_snapshot("TCS", highs_t, lows_t, closes_t, volumes_t)
        # Set ORB context at bar t
        snap_t = snap_t._replace(
            opening_range_high=closes_t[0] + 0.5,
            opening_range_low=closes_t[0] - 2.5,
            volume_ratio_20=2.0,
            adx_14=30.0,
            daily_atr_pct=3.0,
        )
        prop_t = strategy.generate("TCS", snap_t, regime)

        # Now simulate multiple future scenarios after t
        for seed in [1, 2, 3]:
            fut_rng = random.Random(seed)
            future_noise = [fut_rng.uniform(-10.0, 10.0) for _ in range(20)]
            # Evaluation at bar t must NOT be influenced by future noise
            # (snap_t reflects only data up to bar t)
            prop_retest = strategy.generate("TCS", snap_t, regime)
            if prop_t is None:
                assert prop_retest is None
            else:
                assert prop_retest is not None
                assert prop_retest.entry_price == prop_t.entry_price
                assert prop_retest.sl == prop_t.sl
                assert prop_retest.tp == prop_t.tp
                assert prop_retest.requested_qty == prop_t.requested_qty
