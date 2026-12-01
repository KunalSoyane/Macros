"""
tests/test_upstox_market_calendar.py — Upstox market/timings & market/holidays API filtering tests (Tier U6).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from core.data.client_upstox import UpstoxDataClient
from core.data.validator import CandleData
from core.engine import TradingEngine

IST = timezone(timedelta(hours=5, minutes=30))


def _candle(dt_ist: datetime) -> CandleData:
    return CandleData(
        symbol="RELIANCE",
        ts=dt_ist.astimezone(timezone.utc),
        open=1300.0,
        high=1305.0,
        low=1295.0,
        close=1302.0,
        volume=1000.0,
        interval="1m",
        source="upstox_hist",
    )


def test_is_regular_nse_session_special_holiday_and_regular():
    client = UpstoxDataClient(redis_client=MagicMock(get=MagicMock(return_value="live_tok")))

    def fake_get(url, headers, symbol, max_attempts=1, timeout=10.0):
        resp = MagicMock(status_code=200)
        if "2026-11-08" in url:
            # Sunday Muhurat special session: 70 min (1794127800000..1794132000000)
            resp.json.return_value = {
                "status": "success",
                "data": [{"exchange": "NSE", "start_time": 1794127800000, "end_time": 1794132000000}],
            }
        elif "2026-11-10" in url:
            # Holiday: NSE absent
            resp.json.return_value = {
                "status": "success",
                "data": [{"exchange": "MCX", "start_time": 1794310200000, "end_time": 1794335100000}],
            }
        else:
            # Regular session: 09:15..15:30 IST (375 min)
            resp.json.return_value = {
                "status": "success",
                "data": [{"exchange": "NSE", "start_time": 1796096700000, "end_time": 1796119200000}],
            }
        return resp

    with patch.object(client, "_get_with_retry", side_effect=fake_get):
        assert client.is_regular_nse_session(date(2026, 11, 8)) is False   # Sunday special session
        assert client.is_regular_nse_session(date(2026, 11, 10)) is False  # Holiday
        assert client.is_regular_nse_session(date(2026, 12, 1)) is True    # Regular session


def test_warmup_filter_uses_api_instead_of_bar_count():
    """Even if 2026-11-08 or 2026-11-10 had bars, API verdict False excludes them while regular session is kept."""
    c_special = _candle(datetime(2026, 11, 8, 13, 30, tzinfo=IST))
    c_holiday = _candle(datetime(2026, 11, 10, 9, 15, tzinfo=IST))
    # Only 2 bars on regular day (would fail <375 bar-count heuristic if API wasn't used!)
    c_regular = _candle(datetime(2026, 11, 11, 9, 15, tzinfo=IST))
    c_today = _candle(datetime(2026, 12, 1, 9, 15, tzinfo=IST))

    verdicts = {
        date(2026, 11, 8): False,
        date(2026, 11, 10): False,
        date(2026, 11, 11): True,
    }
    filtered = TradingEngine._filter_valid_warmup_candles(
        [c_special, c_holiday, c_regular, c_today],
        today_ist_date=date(2026, 12, 1),
        session_checker=lambda d: verdicts.get(d),
    )
    dates = {c.ts.astimezone(IST).date() for c in filtered}
    assert dates == {date(2026, 11, 11), date(2026, 12, 1)}


def test_lookback_skips_holiday_via_api():
    verdicts = {
        date(2026, 11, 10): False,  # Holiday
        date(2026, 11, 9): True,
    }
    ref = datetime(2026, 11, 11, 9, 20, tzinfo=IST)
    dt = TradingEngine._get_trading_days_lookback(
        n_sessions=1, ref_dt=ref, session_checker=lambda d: verdicts.get(d)
    )
    assert dt.astimezone(IST).date() == date(2026, 11, 9)


def test_calendar_cached_per_ist_day_and_fast_fallback_under_2s():
    """S0.8: Holidays/timings cached per IST day; API failure falls back in <2s without stalling 54-symbol cycle."""
    import time
    import httpx

    client = UpstoxDataClient(redis_client=MagicMock(get=MagicMock(return_value="live_tok")))
    client.reset_cycle_calendar_stats()

    # 1. Successful calls cached per IST day (only 1 HTTP call each across 54 symbols)
    r_ok_hol = MagicMock(status_code=200)
    r_ok_hol.json.return_value = {"status": "success", "data": [{"date": "2026-11-10"}]}
    r_ok_tim = MagicMock(status_code=200)
    r_ok_tim.json.return_value = {
        "status": "success",
        "data": [{"exchange": "NSE", "start_time": 1796096700000, "end_time": 1796119200000}],
    }

    with patch.object(client, "_get_with_retry", side_effect=[r_ok_hol, r_ok_tim]) as mock_get:
        for _ in range(54):
            assert len(client.fetch_market_holidays()) == 1
            assert client.is_regular_nse_session(date(2026, 12, 1)) is True
        assert mock_get.call_count == 2  # 1 holidays + 1 timings, NOT 108!
    assert client.calendar_time_sec_cycle < 0.5

    # 2. Timeout / failure falls back to None (bar-count heuristic) in < 2s across 54 symbols
    client2 = UpstoxDataClient(redis_client=MagicMock(get=MagicMock(return_value="live_tok")))
    client2.reset_cycle_calendar_stats()
    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.get.side_effect = httpx.TimeoutException("simulated 1.5s timeout")

    t0 = time.perf_counter()
    with patch("core.data.client_upstox.httpx.Client", return_value=mock_http):
        for _ in range(54):
            assert client2.is_regular_nse_session(date(2026, 11, 29)) is None
    elapsed = time.perf_counter() - t0
    assert elapsed < 2.0
    assert mock_http.get.call_count == 1  # Negative result cached for IST day, no 54x stall!
