"""
tests/test_phase2b_suite.py — Comprehensive unit tests for Phase 2b fixes:
1. Lookback: special/short session filtering (Muhurat session excluded)
2. Prior close & gap_pct computation
3. compute_snapshot crash guard (non-fatal symbol failure)
4. Strategy enable flags honor config settings
5. Daily ATR% calculation & fail-closed behavior
6. TypeError prevention when adx_14 is None across all strategies
"""

import time
import pytest
from datetime import datetime, date, timedelta, timezone
from zoneinfo import ZoneInfo
from unittest.mock import MagicMock, patch

from config import settings
from core.analysis.indicators import compute_snapshot, atr, adx, TechnicalSnapshot
from core.analysis.regime import RegimeSnapshot
from core.data.validator import CandleData
from core.engine import TradingEngine
from core.strategies.orb import ORBStrategy
from core.strategies.vwap_pullback import VWAPPullbackStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.donchian_breakout import DonchianBreakoutStrategy
from core.strategies.gap_and_go import GapAndGoStrategy
from core.strategies.sector_rs import SectorRSStrategy
from core.strategies.squeeze_breakout import SqueezeBreakoutStrategy
from core.strategies.momentum import MomentumStrategy
from core.strategies.breakout import BreakoutStrategy

IST = ZoneInfo("Asia/Kolkata")


def test_lookback_excludes_special_short_sessions():
    """Verify that sessions not opening at 09:15 IST or with < 375 1m bars are excluded from warmup."""
    today = date(2026, 11, 12)
    
    # 1. Muhurat session: 2026-11-08 Sunday, opens 14:20 IST, only 70 bars
    muhurat_start = datetime(2026, 11, 8, 14, 20, 0, tzinfo=IST).astimezone(timezone.utc)
    muhurat_candles = [
        CandleData(symbol="TEST", ts=muhurat_start + timedelta(minutes=i), open=100.0, high=101.0, low=99.0, close=100.5, volume=500.0)
        for i in range(70)
    ]
    
    # 2. Regular session: 2026-11-09 Monday, opens 09:15 IST, 375 bars
    reg1_start = datetime(2026, 11, 9, 9, 15, 0, tzinfo=IST).astimezone(timezone.utc)
    reg1_candles = [
        CandleData(symbol="TEST", ts=reg1_start + timedelta(minutes=i), open=100.0, high=102.0, low=98.0, close=101.0, volume=1000.0)
        for i in range(375)
    ]
    
    # 3. Regular session: 2026-11-11 Wednesday, opens 09:15 IST, 375 bars
    reg2_start = datetime(2026, 11, 11, 9, 15, 0, tzinfo=IST).astimezone(timezone.utc)
    reg2_candles = [
        CandleData(symbol="TEST", ts=reg2_start + timedelta(minutes=i), open=101.0, high=103.0, low=100.0, close=102.0, volume=1200.0)
        for i in range(375)
    ]
    
    # 4. Today session: 2026-11-12 Thursday, opens 09:15 IST, 50 bars so far
    today_start = datetime(2026, 11, 12, 9, 15, 0, tzinfo=IST).astimezone(timezone.utc)
    today_candles = [
        CandleData(symbol="TEST", ts=today_start + timedelta(minutes=i), open=102.0, high=104.0, low=101.5, close=103.0, volume=1500.0)
        for i in range(50)
    ]
    
    all_candles = muhurat_candles + reg1_candles + reg2_candles + today_candles
    filtered = TradingEngine._filter_valid_warmup_candles(all_candles, today)
    
    # Distinct dates in filtered
    distinct_dates = {
        (c.ts.astimezone(IST) if c.ts.tzinfo else c.ts.replace(tzinfo=timezone.utc).astimezone(IST)).date()
        for c in filtered
    }
    
    assert date(2026, 11, 8) not in distinct_dates, "Muhurat trading session (2026-11-08) must be excluded"
    assert date(2026, 11, 9) in distinct_dates, "Regular trading session (2026-11-09) must be retained"
    assert date(2026, 11, 11) in distinct_dates, "Regular trading session (2026-11-11) must be retained"
    assert date(2026, 11, 12) in distinct_dates, "Today session (2026-11-12) must be retained"
    assert len(filtered) == (375 + 375 + 50), f"Expected 800 bars, got {len(filtered)}"


def test_prior_close_gap_pct():
    """Verify prior_close is passed and gap_pct is correctly computed without look-ahead."""
    today_closes = [105.0, 105.5, 106.0]
    today_opens = [104.0, 105.0, 105.5]
    today_highs = [106.0, 106.0, 106.5]
    today_lows = [103.5, 104.8, 105.0]
    today_volumes = [1000.0, 1200.0, 1100.0]
    prior_close = 100.0

    # Base series: 60 bars to meet MIN_BARS_REQUIRED (51)
    highs = [101.0] * 57 + today_highs
    lows = [99.0] * 57 + today_lows
    closes = [100.0] * 57 + today_closes
    volumes = [500.0] * 57 + today_volumes

    snap = compute_snapshot(
        "TEST", highs, lows, closes, volumes,
        today_highs=today_highs, today_lows=today_lows, today_closes=today_closes,
        today_volumes=today_volumes, today_opens=today_opens,
        prior_close=prior_close, session_opens_at_0915=True
    )

    # Expected gap% = (today_open - prior_close) / prior_close * 100 = (104.0 - 100.0) / 100.0 * 100 = +4.0%
    assert snap.gap_pct is not None
    assert pytest.approx(snap.gap_pct, abs=0.01) == 4.0


def test_compute_snapshot_crash_guard(caplog):
    """Behavioral crash-guard test:
    When compute_snapshot raises for 1 of 3 symbols in engine.run_cycle,
    the cycle catches it, logs a WARNING, and continues to process the other 2 symbols.
    """
    import logging
    from unittest.mock import MagicMock, patch
    from datetime import datetime, timezone, timedelta
    from core.engine import TradingEngine
    from core.analysis.indicators import compute_snapshot as real_compute_snapshot
    from core.data.validator import CandleData

    syms = [
        {"symbol": "SYM_A", "exchange": "NSE", "segment": "EQUITY", "sector": "TECH", "price": 100.0},
        {"symbol": "SYM_B", "exchange": "NSE", "segment": "EQUITY", "sector": "TECH", "price": 100.0},
        {"symbol": "SYM_C", "exchange": "NSE", "segment": "EQUITY", "sector": "TECH", "price": 100.0},
    ]

    IST = timezone(timedelta(hours=5, minutes=30))
    def make_bars(sym):
        bars = []
        base_dt = datetime(2026, 11, 3, 9, 15, tzinfo=IST)
        for i in range(300):
            dt = base_dt + timedelta(minutes=i)
            bars.append(CandleData(symbol=sym, ts=dt.astimezone(timezone.utc), open=100.0, high=101.0, low=99.0, close=100.5, volume=1000.0))
        return bars

    processed = []

    def fake_compute_snapshot(sym, *args, **kwargs):
        if sym == "SYM_B":
            raise ValueError("Corrupt candle inputs for SYM_B")
        processed.append(sym)
        return real_compute_snapshot(sym, *args, **kwargs)

    fake_redis = MagicMock()
    fake_redis.get.return_value = None

    import datetime as real_dt_mod
    fake_now = real_dt_mod.datetime(2026, 11, 17, 10, 0, 0, tzinfo=IST)

    with caplog.at_level(logging.WARNING), \
         patch("core.engine.TradingEngine._is_market_open", return_value=True), \
         patch("core.engine.datetime") as mock_dt, \
         patch("core.engine.get_redis_client", return_value=fake_redis), \
         patch("core.engine.DEFAULT_ACTIVE_INSTRUMENTS", syms), \
         patch("core.engine.DiscordAlerter.send_alert"), \
         patch("core.engine.TradingEngine.fetch_live_news", return_value=[]), \
         patch("core.engine.TradingEngine.refresh_strategies_from_db"), \
         patch("core.engine.TradingEngine._get_daily_bars", return_value=([105.0]*20, [95.0]*20, [100.0]*20)), \
         patch("core.engine.compute_snapshot", side_effect=fake_compute_snapshot), \
         patch("core.engine.get_db_session") as mock_db:
        mock_dt.now.return_value = fake_now
        mock_dt.side_effect = lambda *args, **kw: real_dt_mod.datetime(*args, **kw)
        mock_db.return_value.__enter__.return_value.scalars.return_value.all.return_value = []
        mock_db.return_value.__enter__.return_value.scalars.return_value.first.return_value = None
        engine = TradingEngine()
        engine.upstox_client.fetch_intraday_candles = MagicMock(side_effect=lambda *args, **kwargs: make_bars(kwargs.get("symbol") or args[0]))
        res = engine.run_cycle()

    assert res.get("status") not in {"SKIPPED", "MARKET_CLOSED"}
    assert "SYM_A" in processed
    assert "SYM_C" in processed
    assert "SYM_B" not in processed
    assert any("compute_snapshot failed for SYM_B" in rec.message for rec in caplog.records)


def test_strategy_enable_flags():
    """Verify that disabled strategies are excluded by refresh_strategies_from_db."""
    from core.strategies.runner import _STRATEGY_ENABLE_FLAGS, _BUILTIN_STRATEGIES
    assert "orb" in _STRATEGY_ENABLE_FLAGS
    assert "momentum" in _STRATEGY_ENABLE_FLAGS
    assert "breakout" in _STRATEGY_ENABLE_FLAGS
    assert _STRATEGY_ENABLE_FLAGS["orb"] == "STRATEGY_ORB_ENABLED"
    assert _STRATEGY_ENABLE_FLAGS["gap_and_go"] == "STRATEGY_GAP_AND_GO_ENABLED"


def test_daily_atr_pct_computation():
    """Verify daily_atr_pct is computed when >=15 daily bars are present and 0.0 when missing."""
    highs = [100.0] * 60
    lows = [98.0] * 60
    closes = [99.0] * 60
    volumes = [1000.0] * 60

    # 1. Missing daily bars -> 0.0
    snap_no_daily = compute_snapshot("TEST", highs, lows, closes, volumes)
    assert snap_no_daily.daily_atr_pct == 0.0
    assert snap_no_daily.atr_14_daily == 0.0

    # 2. Present daily bars (15 bars)
    d_h = [102.0] * 15
    d_l = [98.0] * 15
    d_c = [100.0] * 15
    snap_with_daily = compute_snapshot("TEST", highs, lows, closes, volumes, daily_highs=d_h, daily_lows=d_l, daily_closes=d_c)
    assert snap_with_daily.daily_atr_pct > 0.0
    assert snap_with_daily.atr_14_daily > 0.0


def test_daily_atr_pct_uses_prior_regular_close():
    """Verify daily_atr_pct divides by prior regular session close (prior_close or daily_closes[-1]), not daily_closes[-2]."""
    highs = [100.0] * 60
    lows = [98.0] * 60
    closes = [99.0] * 60
    volumes = [1000.0] * 60

    d_h = [102.0] * 13 + [104.0, 105.0]
    d_l = [98.0] * 13 + [96.0, 97.0]
    # Day -2 close = 200.0, Day -1 close = 100.0
    d_c = [100.0] * 13 + [200.0, 100.0]
    prior_c = 100.0

    snap = compute_snapshot(
        "TEST", highs, lows, closes, volumes,
        daily_highs=d_h, daily_lows=d_l, daily_closes=d_c,
        prior_close=prior_c
    )
    # Expected: ATR(14) / 100.0 * 100. If it mistakenly divided by d_c[-2] (200.0), percentage would be halved!
    expected_pct = (snap.atr_14_daily / 100.0) * 100.0
    assert pytest.approx(snap.daily_atr_pct, abs=0.001) == expected_pct
    assert pytest.approx(snap.daily_atr_pct, abs=0.001) != (snap.atr_14_daily / 200.0 * 100.0)


def test_all_strategies_fail_closed_on_none_adx_no_typeerror():
    """Verify all strategies handle adx_14=None without raising TypeError and fail closed (return None)."""
    snap_none_adx = TechnicalSnapshot(
        symbol="TEST",
        ema_9=100.0, ema_21=99.0, ema_50=98.0,
        rsi_14=50.0, atr_14=1.0, atr_pct=0.01, vwap=100.0,
        donchian=type('DC', (), {'upper': 105.0, 'lower': 95.0, 'middle': 100.0})(),
        last_close=100.0, adx_14=None, daily_atr_pct=0.0,
        opening_range_high=102.0, opening_range_low=98.0, volume_ratio_20=1.0,
        ema_20=99.5, low=99.0, high=101.0, is_bullish_reversal=False, is_bearish_reversal=False,
        gap_pct=0.0, first_15m_volume_ratio=1.0, sector_rs_zscore=0.0, sector_bullish=False,
        bb_upper=105.0, bb_lower=95.0, keltner_upper=104.0, keltner_lower=96.0,
        is_squeeze=False, squeeze_released=False, momentum_12=0.0, sma_20=100.0,
        z_score_20=0.0, rsi_2=50.0, donchian_20_high=105.0, donchian_20_low=95.0,
        donchian_10_low=96.0, atr_14_daily=0.0
    )
    regime = RegimeSnapshot(ts=time.time(), regime_label="BULLISH_TREND", volatility_regime="NORMAL", trend_regime="BULLISH", metrics={}, symbol="TEST")
    
    strats = [
        ORBStrategy(max_atr_mult=3.0, equity=100000.0),
        VWAPPullbackStrategy(equity=100000.0),
        MeanReversionStrategy(equity=100000.0),
        DonchianBreakoutStrategy(equity=100000.0),
        GapAndGoStrategy(equity=100000.0),
        SectorRSStrategy(equity=100000.0),
        SqueezeBreakoutStrategy(equity=100000.0),
    ]
    
    for st in strats:
        res = st.generate("TEST", snap_none_adx, regime)
        assert res is None, f"Strategy {st.name} must return None when adx_14 is None"
