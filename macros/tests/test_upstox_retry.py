"""
tests/test_upstox_retry.py — Bounded retry and Retry-After tests for UpstoxDataClient (Tier U3).
"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import httpx
import pytest

from core.data.client_upstox import (
    MarketDataAuthError,
    MarketDataUnreachableError,
    UpstoxDataClient,
)


def _make_resp(status_code: int, json_body: dict | None = None, headers: dict | None = None) -> MagicMock:
    resp = MagicMock(spec=httpx.Response)
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.json.return_value = json_body or {}
    resp.text = str(json_body or "")
    return resp


def test_retry_respects_retry_after_header_and_succeeds():
    client = UpstoxDataClient(redis_client=MagicMock(get=MagicMock(return_value="live_tok")))
    r429 = _make_resp(429, headers={"Retry-After": "0.25"})
    r200 = _make_resp(200, json_body={"data": {"candles": [["2026-12-01T09:15:00+05:30", 10.0, 11.0, 9.5, 10.5, 100]]}})

    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.get.side_effect = [r429, r200]

    with patch("core.data.client_upstox.httpx.Client", return_value=mock_http), \
         patch("core.data.client_upstox.time.sleep") as mock_sleep:
        candles = client.fetch_intraday_candles(instrument_key="NSE_EQ|INE00YI01010", symbol="OLAELEC")

    assert len(candles) == 1
    assert mock_http.get.call_count == 2
    mock_sleep.assert_called_once_with(0.25)


def test_retry_is_bounded_and_caps_retry_after():
    client = UpstoxDataClient(redis_client=MagicMock(get=MagicMock(return_value="live_tok")))
    r429 = _make_resp(429, headers={"Retry-After": "999"})

    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.get.side_effect = [r429, r429, r429, r429]

    with patch("core.data.client_upstox.httpx.Client", return_value=mock_http), \
         patch("core.data.client_upstox.time.sleep") as mock_sleep:
        candles = client.fetch_intraday_candles(instrument_key="NSE_EQ|INE00YI01010", symbol="OLAELEC")

    assert candles == []
    assert mock_http.get.call_count == 3
    assert [c.args[0] for c in mock_sleep.call_args_list] == [5.0, 5.0]


def test_auth_error_never_retries():
    client = UpstoxDataClient(redis_client=MagicMock(get=MagicMock(return_value="live_tok")))
    r401 = _make_resp(401)

    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.get.return_value = r401

    with patch("core.data.client_upstox.httpx.Client", return_value=mock_http), \
         patch("core.data.client_upstox.time.sleep") as mock_sleep:
        with pytest.raises(MarketDataAuthError):
            client.fetch_intraday_candles(instrument_key="NSE_EQ|INE00YI01010", symbol="OLAELEC")

    assert mock_http.get.call_count == 1
    mock_sleep.assert_not_called()


def test_timeout_retries_bounded_then_raises_unreachable():
    client = UpstoxDataClient(redis_client=MagicMock(get=MagicMock(return_value="live_tok")))

    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.get.side_effect = httpx.TimeoutException("read timeout")

    with patch("core.data.client_upstox.httpx.Client", return_value=mock_http), \
         patch("core.data.client_upstox.time.sleep") as mock_sleep:
        with pytest.raises(MarketDataUnreachableError):
            client.fetch_intraday_candles(instrument_key="NSE_EQ|INE00YI01010", symbol="OLAELEC")

    assert mock_http.get.call_count == 3
    assert [c.args[0] for c in mock_sleep.call_args_list] == [0.5, 1.0]
