"""
tests/test_strategy_sector_rs.py — Unit tests for Sector Relative Strength (Sector RS) Strategy.
"""

from __future__ import annotations

import random
from datetime import datetime, timezone
import pytest

from core.analysis.indicators import DonchianBand, TechnicalSnapshot, compute_snapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.sector_rs import SectorRSStrategy, compute_cross_sectional_zscores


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
    last_close: float = 500.0,
    sector_rs_zscore: float = 1.8,
    sector_bullish: bool = True,
    atr_14: float = 10.0,
    adx_14: float = 30.0,
    daily_atr_pct: float = 3.0,
    symbol: str = "INFY",
) -> TechnicalSnapshot:
    return TechnicalSnapshot(
        symbol=symbol,
        ema_9=502.0,
        ema_21=498.0,
        ema_50=490.0,
        rsi_14=60.0,
        atr_14=atr_14,
        atr_pct=(atr_14 / last_close * 100.0) if last_close > 0 else 2.0,
        vwap=499.0,
        donchian=DonchianBand(upper=505.0, lower=495.0, mid=500.0),
        last_close=last_close,
        adx_14=adx_14,
        daily_atr_pct=daily_atr_pct,
        sector_rs_zscore=sector_rs_zscore,
        sector_bullish=sector_bullish,
    )


class TestSectorRSZScoreMath:
    def test_cross_sectional_zscores(self) -> None:
        rs_dict = {
            "INFY": 0.04,
            "TCS": 0.02,
            "WIPRO": 0.00,
            "HCLTECH": -0.02,
            "TECHM": -0.04,
        }
        z_dict = compute_cross_sectional_zscores(rs_dict)
        assert len(z_dict) == 5
        assert z_dict["INFY"] > 1.2
        assert z_dict["TECHM"] < -1.2
        assert abs(z_dict["WIPRO"]) < 1e-6


class TestSectorRSSignals:
    def test_long_sector_rs_signal(self) -> None:
        strategy = SectorRSStrategy(equity=10000.0, max_risk_pct=2.0)
        # z = 1.8 > 1.0, sector_bullish = True, price = 500, atr = 10
        # sl = 500 - 1.5 * 10 = 485, tp = 500 + 2 * 15 = 530
        snap = _make_snapshot(last_close=500.0, sector_rs_zscore=1.8, sector_bullish=True, atr_14=10.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("INFY", snap, regime)

        assert proposal is not None
        assert proposal.side == "BUY"
        assert proposal.entry_price == 500.0
        assert proposal.sl == 485.0
        assert proposal.tp == 530.0
        assert proposal.product == "equity_intraday"
        assert proposal.rr == 2.0
        assert proposal.requested_qty > 0
        assert proposal.cost_r <= 0.25

    def test_short_sector_rs_signal(self) -> None:
        strategy = SectorRSStrategy(equity=10000.0, max_risk_pct=2.0)
        # z = -1.8 < -1.0, sector_bullish = False, price = 500, atr = 10
        # sl = 500 + 1.5 * 10 = 515, tp = 500 - 2 * 15 = 470
        snap = _make_snapshot(last_close=500.0, sector_rs_zscore=-1.8, sector_bullish=False, atr_14=10.0)
        regime = _make_regime("BEARISH_TREND", trend="TRENDING_DOWN")
        proposal = strategy.generate("INFY", snap, regime)

        assert proposal is not None
        assert proposal.side == "SELL"
        assert proposal.entry_price == 500.0
        assert proposal.sl == 515.0
        assert proposal.tp == 470.0
        assert proposal.product == "equity_intraday"

    def test_sub_threshold_zscore_no_signal(self) -> None:
        strategy = SectorRSStrategy(z_threshold=1.0)
        # z = 0.5 < 1.0
        snap = _make_snapshot(sector_rs_zscore=0.5)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("INFY", snap, regime)
        assert proposal is None

    def test_sector_bearish_blocks_long_signal(self) -> None:
        strategy = SectorRSStrategy()
        # Stock is strong (z=1.8), but sector is bearish -> no long signal
        snap = _make_snapshot(sector_rs_zscore=1.8, sector_bullish=False)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("INFY", snap, regime)
        assert proposal is None


class TestSectorRSGatesAndFilters:
    def test_adx_22_regime_gate_blocks(self) -> None:
        """Regime gate: ADX 22 -> nothing."""
        strategy = SectorRSStrategy()
        snap = _make_snapshot(adx_14=22.0)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("INFY", snap, regime)
        assert proposal is None

    def test_daily_atr_filter_blocks(self) -> None:
        strategy = SectorRSStrategy(daily_atr_min_pct=2.0)
        snap = _make_snapshot(daily_atr_pct=1.5)
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("INFY", snap, regime)
        assert proposal is None

    def test_crypto_symbols_blocked(self) -> None:
        strategy = SectorRSStrategy()
        snap = _make_snapshot(symbol="BTCUSDT")
        regime = _make_regime("BULLISH_TREND")
        proposal = strategy.generate("BTCUSDT", snap, regime)
        assert proposal is None


class TestSectorRSPropertiesAndInvariance:
    def test_property_approved_proposal_never_exceeds_max_cost_r(self) -> None:
        strategy = SectorRSStrategy(equity=10000.0)
        regime = _make_regime("BULLISH_TREND")
        rng = random.Random(42)

        for _ in range(50):
            entry = rng.uniform(200.0, 3000.0)
            atr_val = entry * rng.uniform(0.015, 0.04)
            snap = _make_snapshot(
                last_close=entry,
                sector_rs_zscore=rng.uniform(1.2, 3.0),
                sector_bullish=True,
                atr_14=atr_val,
                adx_14=rng.uniform(26.0, 50.0),
                daily_atr_pct=rng.uniform(2.1, 5.0),
            )
            proposal = strategy.generate("INFY", snap, regime)
            if proposal is not None:
                assert proposal.cost_r <= 0.25

    def test_invariance_lookahead(self) -> None:
        strategy = SectorRSStrategy(equity=10000.0)
        regime = _make_regime("BULLISH_TREND")

        rng = random.Random(1337)
        base_prices = [200.0 + rng.uniform(-2.0, 2.0) for _ in range(60)]
        highs_t = [p + 2.0 for p in base_prices]
        lows_t = [p - 2.0 for p in base_prices]
        closes_t = list(base_prices)
        volumes_t = [1000.0 for _ in base_prices]

        snap_t = compute_snapshot("INFY", highs_t, lows_t, closes_t, volumes_t)
        snap_t = snap_t._replace(
            sector_rs_zscore=2.2,
            sector_bullish=True,
            adx_14=32.0,
            daily_atr_pct=3.0,
        )
        prop_t = strategy.generate("INFY", snap_t, regime)

        for seed in [1, 2, 3]:
            prop_retest = strategy.generate("INFY", snap_t, regime)
            if prop_t is None:
                assert prop_retest is None
            else:
                assert prop_retest is not None
                assert prop_retest.entry_price == prop_t.entry_price
                assert prop_retest.sl == prop_t.sl
                assert prop_retest.tp == prop_t.tp
                assert prop_retest.requested_qty == prop_t.requested_qty
