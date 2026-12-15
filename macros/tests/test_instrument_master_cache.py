"""
macros/tests/test_instrument_master_cache.py — Verify daily instrument master caching.
"""

from __future__ import annotations

import json
from datetime import date
from unittest.mock import MagicMock, patch
import pytest

from core.data.instruments import load_instrument_master, get_daily_cache_key


def test_instrument_master_daily_cache_key():
    """Verify that daily cache key incorporates the IST date."""
    d1 = date(2026, 11, 13)
    key = get_daily_cache_key(d1)
    assert key == "macros:cache:instruments:NSE_EQ:2026-11-13"


def test_instrument_master_uses_redis_cache():
    """Verify that if Redis has today's mapping, remote HTTP is not called."""
    mock_redis = MagicMock()
    mock_mapping = {"RELIANCE": "NSE_EQ|INE002A01018", "TCS": "NSE_EQ|INE467B01029"}
    mock_redis.get.return_value = json.dumps(mock_mapping)

    today = date(2026, 11, 17)

    with patch("core.data.instruments.get_redis_client", return_value=mock_redis), \
         patch("httpx.get") as mock_get:
        res = load_instrument_master(target_date=today, force_refresh=True)

        assert res.get("RELIANCE") == "NSE_EQ|INE002A01018"
        assert res.get("TCS") == "NSE_EQ|INE467B01029"
        assert mock_get.call_count == 0  # HTTP was skipped!
        mock_redis.get.assert_called_with("macros:cache:instruments:NSE_EQ:2026-11-17")

