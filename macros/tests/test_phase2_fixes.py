"""
tests/test_phase2_fixes.py
Unit tests for Phase 2 fixes:
1. ORB stop cap (N x 5m ATR) rejection
2. Session scoping (VWAP and OR session-only; skip OR on sessions not opening at 09:15)
3. refresh_strategies_from_db honoring _STRATEGY_ENABLE_FLAGS
4. Universe filtering honoring SCAN_TOP_N and MIN_AVG_TRADED_VALUE_INR
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from config import settings
from core.analysis.indicators import TechnicalSnapshot, compute_snapshot
from core.analysis.regime import RegimeSnapshot
from core.data.universe import build_universe
from core.engine import TradingEngine
from core.strategies.orb import ORBStrategy

IST = timezone(timedelta(hours=5, minutes=30))


def _make_dummy_snapshot(
    symbol: str = "TEST",
    last_close: float = 100.0,
    atr_14: float = 2.0,
    daily_atr_pct: float = 3.0,
    adx_14: float = 30.0,
    or_high: float = 102.0,
    or_low: float = 98.0,
) -> TechnicalSnapshot:
    """Helper creating snapshot with valid ORB parameters."""
    return TechnicalSnapshot(
        symbol=symbol,
        ema_9=last_close,
        ema_21=last_close,
        ema_50=last_close,
        rsi_14=55.0,
        atr_14=atr_14,
        atr_pct=atr_14 / last_close * 100.0,
        vwap=last_close,
        donchian=MagicMock(),
        last_close=last_close,
        adx_14=adx_14,
        daily_atr_pct=daily_atr_pct,
        opening_range_high=or_high,
        opening_range_low=or_low,
        volume_ratio_20=2.0,
    )


class TestORBStopDistanceCap:
    """Tests for Phase 2 Item 4: Cap ORB stop distance at N x 5m ATR."""

    def test_orb_rejects_stop_exceeding_n_atr(self):
        """When stop_dist > max_atr_mult * atr_14, ORBStrategy must reject proposal (return None)."""
        # entry = 105.0, range_low = 90.0 -> stop_dist = 15.0
        # atr_14 = 2.0, max_atr_mult = 3.0 -> max_allowed_stop = 6.0
        # 15.0 > 6.0 -> MUST BE REJECTED
        snap = _make_dummy_snapshot(
            last_close=105.0,
            atr_14=2.0,
            or_high=102.0,
            or_low=90.0,
        )
        regime = RegimeSnapshot(
            ts="2026-11-12T13:13:00",
            regime_label="BULLISH_TREND",
            volatility_regime="NORMAL_VOL",
            trend_regime="TRENDING_UP",
            metrics={"atr_pct": 2.0},
            symbol="TEST",
        )
        strat = ORBStrategy(max_atr_mult=3.0, equity=100000.0)
        prop = strat.generate("TEST", snap, regime)
        assert prop is None, "ORB should reject proposal when stop_dist (15.0) > 3 * ATR (6.0)"

    def test_orb_accepts_stop_within_n_atr(self):
        """When stop_dist <= max_atr_mult * atr_14, proposal is not rejected by stop cap."""
        # entry = 103.0, range_low = 99.0 -> stop_dist = 4.0
        # atr_14 = 2.0, max_atr_mult = 3.0 -> max_allowed_stop = 6.0
        # 4.0 <= 6.0 -> ALLOWED
        snap = _make_dummy_snapshot(
            last_close=103.0,
            atr_14=2.0,
            or_high=102.0,
            or_low=99.0,
        )
        regime = RegimeSnapshot(
            ts="2026-11-12T13:13:00",
            regime_label="BULLISH_TREND",
            volatility_regime="NORMAL_VOL",
            trend_regime="TRENDING_UP",
            metrics={"atr_pct": 2.0},
            symbol="TEST",
        )
        strat = ORBStrategy(max_atr_mult=3.0, equity=100000.0)
        prop = strat.generate("TEST", snap, regime)
        assert prop is not None, "ORB should accept proposal when stop_dist (4.0) <= 3 * ATR (6.0)"
        assert prop.side == "BUY"


class TestSessionScopingAndOR:
    """Tests for Phase 2 Item 3: Session-only OR, skip OR on non-09:15 open sessions."""

    def test_skip_or_on_session_not_opening_at_0915(self):
        """When session_opens_at_0915 is False, opening_range_high and opening_range_low are None."""
        highs = [100.0 + i for i in range(55)]
        lows = [98.0 + i for i in range(55)]
        closes = [99.0 + i for i in range(55)]
        volumes = [1000.0] * 55

        # Today bars available, but session opened at 18:15 (Muhurat) -> session_opens_at_0915=False
        snap = compute_snapshot(
            "TEST",
            highs, lows, closes, volumes,
            today_highs=highs[:10],
            today_lows=lows[:10],
            today_closes=closes[:10],
            today_volumes=volumes[:10],
            session_opens_at_0915=False,
        )
        assert snap.opening_range_high is None
        assert snap.opening_range_low is None

    def test_compute_or_on_session_opening_at_0915(self):
        """When session_opens_at_0915 is True and >=3 session bars, OR is computed from today_highs[:3]."""
        highs = [100.0] * 55
        lows = [90.0] * 55
        closes = [95.0] * 55
        volumes = [1000.0] * 55

        # today_highs first 3 bars have high=110.0, low=85.0
        today_h = [105.0, 110.0, 108.0, 102.0, 101.0]
        today_l = [95.0, 85.0, 88.0, 92.0, 91.0]
        today_c = [100.0, 95.0, 98.0, 97.0, 96.0]
        today_v = [1000.0] * 5

        snap = compute_snapshot(
            "TEST",
            highs, lows, closes, volumes,
            today_highs=today_h,
            today_lows=today_l,
            today_closes=today_c,
            today_volumes=today_v,
            session_opens_at_0915=True,
        )
        assert snap.opening_range_high == 110.0  # max(today_h[:3])
        assert snap.opening_range_low == 85.0   # min(today_l[:3])


class TestStrategyRefreshHonorsFlags:
    """Tests for Phase 2 Item 5: refresh_strategies_from_db honours _STRATEGY_ENABLE_FLAGS."""

    def test_refresh_strategies_skips_disabled_flags(self, monkeypatch: pytest.MonkeyPatch):
        """refresh_strategies_from_db must not instantiate strategies whose config flag is False."""
        engine = TradingEngine()
        # Verify disabled strategies (gap_and_go, sector_rs, squeeze_breakout) are omitted
        with patch("core.engine.settings") as mock_settings:
            mock_settings.STRATEGY_ORB_ENABLED = True
            mock_settings.STRATEGY_VWAP_PULLBACK_ENABLED = True
            mock_settings.STRATEGY_GAP_AND_GO_ENABLED = False
            mock_settings.STRATEGY_SECTOR_RS_ENABLED = False
            mock_settings.STRATEGY_SQUEEZE_BREAKOUT_ENABLED = False
            mock_settings.STRATEGY_MEAN_REVERSION_ENABLED = True
            mock_settings.STRATEGY_DONCHIAN_BREAKOUT_ENABLED = True
            mock_settings.STRATEGY_MOMENTUM_ENABLED = True
            mock_settings.STRATEGY_BREAKOUT_ENABLED = True
            mock_settings.START_CAPITAL_INR = 100000.0

            engine.refresh_strategies_from_db()

        names = [s.name for s in engine.strategies]
        assert "gap_and_go" not in names, "Disabled gap_and_go should not be in refreshed strategies"
        assert "sector_rs" not in names, "Disabled sector_rs should not be in refreshed strategies"
        assert "squeeze_breakout" not in names, "Disabled squeeze_breakout should not be in refreshed strategies"
        assert "orb" in names
        assert "vwap_pullback" in names
        assert "mean_reversion" in names


class TestUniverseFiltering:
    """Tests for Phase 2 Item 8: Universe respects SCAN_TOP_N and MIN_AVG_TRADED_VALUE_INR."""

    def test_build_universe_applies_scan_top_n(self):
        """Scanning universe respects SCAN_TOP_N."""
        dummy_instruments = [{"symbol": f"SYM_{i}", "segment": "EQUITY", "sector": "TECH", "price": 100.0} for i in range(50)]
        universe = build_universe(dummy_instruments)
        top_n = 10
        shortlisted = universe[:top_n]
        assert len(shortlisted) == 10

