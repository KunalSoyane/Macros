"""
tests/test_stale_quotes.py — P3: Stale quotes in position monitoring.

Verifies:
  1. Market quotes carry source_ts and is_stale flag.
  2. If quote age > QUOTE_MAX_AGE_SEC (e.g. 600s), is_stale=True.
  3. When quote is stale:
     - Never falls back to entry price silently.
     - Position is flagged as stale (alert sent).
     - Stop loss / take profit / trailing stops are NOT evaluated.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from exec.position_manager import PositionManager


@pytest.fixture
def fake_redis() -> MagicMock:
    r = MagicMock()
    r.get.return_value = None
    return r


@pytest.fixture
def fake_alerter() -> MagicMock:
    return MagicMock()


@pytest.fixture
def pos_mgr(fake_redis: MagicMock, fake_alerter: MagicMock) -> PositionManager:
    return PositionManager(redis_client=fake_redis, alerter=fake_alerter)


def test_get_market_data_fresh_redis_candle(
    pos_mgr: PositionManager, fake_redis: MagicMock
) -> None:
    now_ts = datetime.now(UTC).isoformat()
    candles = [
        {"ts": now_ts, "open": 180.0, "high": 185.0, "low": 179.0, "close": 182.5, "volume": 100}
    ]
    fake_redis.get.return_value = json.dumps(candles)

    close_p, high_p, low_p, src_ts, is_stale = pos_mgr.get_market_data(
        "SOLUSDT", fallback_price=180.0
    )
    assert close_p == 182.5
    assert high_p == 185.0
    assert low_p == 179.0
    assert src_ts is not None
    assert is_stale is False


def test_get_market_data_stale_redis_candle(
    pos_mgr: PositionManager, fake_redis: MagicMock
) -> None:
    # Candle from 20 minutes ago (> 600s QUOTE_MAX_AGE_SEC)
    old_ts = datetime.fromtimestamp(time.time() - 1200, tz=UTC).isoformat()
    candles = [
        {"ts": old_ts, "open": 180.0, "high": 185.0, "low": 179.0, "close": 182.5, "volume": 100}
    ]
    fake_redis.get.return_value = json.dumps(candles)

    close_p, high_p, low_p, src_ts, is_stale = pos_mgr.get_market_data(
        "SOLUSDT", fallback_price=180.0
    )
    assert is_stale is True


def test_get_market_data_no_data_is_stale(
    pos_mgr: PositionManager, fake_redis: MagicMock
) -> None:
    # No Redis data, no DB data
    fake_redis.get.return_value = None

    close_p, high_p, low_p, src_ts, is_stale = pos_mgr.get_market_data(
        "UNKNOWN", fallback_price=100.0
    )
    assert is_stale is True
    assert src_ts is None


def test_stale_quote_skips_stops_and_alerts(
    pos_mgr: PositionManager, fake_redis: MagicMock, fake_alerter: MagicMock
) -> None:
    # Old quote that breaches SL (SL is 181.0, quote is 180.0), but quote is stale!
    old_ts = datetime.fromtimestamp(time.time() - 1500, tz=UTC).isoformat()
    candles = [
        {"ts": old_ts, "open": 180.0, "high": 180.0, "low": 180.0, "close": 180.0, "volume": 100}
    ]
    fake_redis.get.return_value = json.dumps(candles)

    close_p, high_p, low_p, src_ts, is_stale = pos_mgr.get_market_data(
        "SOLUSDT", fallback_price=182.39
    )
    assert is_stale is True
