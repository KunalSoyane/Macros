"""Warm-up history, cycle isolation, ATR gap, JSON logs, instrument-master cache.

No test may hit a real broker order endpoint.
"""

from __future__ import annotations

import io
import json
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import httpx
import pytest

from config import settings
from core.analysis.indicators import compute_snapshot
from core.data.validator import CandleData
from core.engine import TradingEngine

IST = timezone(timedelta(hours=5, minutes=30))

ORDER_URL_MARKERS = ("/order/place", "/v2/order/", "/v3/order/", "/order/modify")

RELIANCE = {
    "symbol": "RELIANCE",
    "exchange": "NSE",
    "segment": "EQUITY",
    "sector": "ENERGY",
    "price": 2850.0,
}


class _FrozenPatch:
    def __init__(self, obj: object, field: str, value: object) -> None:
        self._obj = obj
        self._field = field
        self._value = value
        self._orig: object = None

    def __enter__(self) -> "_FrozenPatch":
        self._orig = getattr(self._obj, self._field)
        object.__setattr__(self._obj, self._field, self._value)
        return self

    def __exit__(self, *_: object) -> None:
        object.__setattr__(self._obj, self._field, self._orig)


@pytest.fixture(autouse=True)
def _fail_if_order_url_called(monkeypatch: pytest.MonkeyPatch) -> None:
    original_request = httpx.Client.request

    def _guarded(self: httpx.Client, method: str, url: str | httpx.URL, *args: Any, **kwargs: Any) -> httpx.Response:
        url_s = str(url)
        if any(m in url_s for m in ORDER_URL_MARKERS):
            raise AssertionError(f"Test must not call broker order URL: {url_s}")
        return original_request(self, method, url, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "request", _guarded)


def _bar_1m(
    symbol: str,
    session_day: date,
    minute_offset: int,
    price: float = 1000.0,
) -> CandleData:
    start = datetime(session_day.year, session_day.month, session_day.day, 9, 15, tzinfo=IST)
    ts = start + timedelta(minutes=minute_offset)
    return CandleData(
        symbol=symbol,
        ts=ts,
        open=price,
        high=price + 1.0,
        low=price - 1.0,
        close=price,
        volume=1000.0,
        interval="1m",
        source="upstox_live",
    )


def make_1m_bars(symbol: str, session_day: date, count: int, price: float = 1000.0) -> list[CandleData]:
    return [_bar_1m(symbol, session_day, i, price=price + i * 0.01) for i in range(count)]


def test_run_cycle_with_28_today_bars_and_history_evaluates_symbol() -> None:
    """28 completed 5m bars (11:36 IST) plus prior-session history must evaluate the symbol.

    Before warm-up is wired, run_cycle raises ValueError from compute_snapshot (got 28).
    """
    fake_redis = MagicMock()
    fake_redis.get.return_value = None
    today = date(2026, 11, 3)
    today_1m = make_1m_bars("RELIANCE", today, 140)  # 28 completed 5m bars

    with (
        _FrozenPatch(settings, "MACROS_ENV", "paper"),
        patch("core.engine.get_redis_client", return_value=fake_redis),
        patch("core.engine.TradingEngine._is_market_open", return_value=True),
        patch("core.engine.DEFAULT_ACTIVE_INSTRUMENTS", [RELIANCE]),
        patch("core.engine.UpstoxDataClient.fetch_intraday_candles", return_value=today_1m),
        patch("core.engine.DiscordAlerter.send_alert"),
        patch("core.engine.TradingEngine.fetch_live_news", return_value=[]),
        patch("core.engine.TradingEngine.refresh_strategies_from_db"),
        patch("core.engine.get_db_session") as mock_db,
    ):
        mock_db.return_value.__enter__.return_value.scalars.return_value.all.return_value = []
        mock_db.return_value.__enter__.return_value.scalars.return_value.first.return_value = None
        engine = TradingEngine()
        result = engine.run_cycle()

    assert result.get("status") not in {"SKIPPED", "MARKET_CLOSED"}
    assert "error" not in result
    assert result.get("cycle_id")
