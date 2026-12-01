"""
tests/test_upstox_feed_v3.py — Unit tests for optional Upstox V3 WebSocket feed client (Tier U4).
"""
from __future__ import annotations

import asyncio
import json
import struct
from unittest.mock import MagicMock, patch

import pytest

from config import settings
from core.data.client_upstox import MarketDataAuthError
from core.data.feed_v3 import (
    UpstoxMarketFeedV3Client,
    decode_feed_response_ltpc,
)


def _encode_varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _ld(field_no: int, data: bytes) -> bytes:
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(data)) + data


def _build_ltpc_frame(key: str, ltp: float, ltt: int, ltq: int, cp: float) -> bytes:
    ltpc = (
        _encode_varint((1 << 3) | 1) + struct.pack("<d", ltp)
        + _encode_varint((2 << 3) | 0) + _encode_varint(ltt)
        + _encode_varint((3 << 3) | 0) + _encode_varint(ltq)
        + _encode_varint((4 << 3) | 1) + struct.pack("<d", cp)
    )
    feed = _ld(1, ltpc)
    entry = _ld(1, key.encode("utf-8")) + _ld(2, feed)
    return _ld(2, entry)


def test_ws_feed_default_off():
    assert settings.UPSTOX_WS_FEED_ENABLED is False
    client = UpstoxMarketFeedV3Client(token_provider=lambda: "tok")
    with pytest.raises(RuntimeError, match="disabled"):
        client.authorize()


def test_decode_feed_response_ltpc():
    payload = _build_ltpc_frame("NSE_EQ|INE002A01018", 1369.1, 1796120953106, 25, 1360.0)
    ticks = decode_feed_response_ltpc(payload)
    assert "NSE_EQ|INE002A01018" in ticks
    t = ticks["NSE_EQ|INE002A01018"]
    assert t.ltp == pytest.approx(1369.1)
    assert t.ltt_ms == 1796120953106
    assert t.ltq == 25
    assert t.cp == pytest.approx(1360.0)


def test_subscribe_payload_ltpc():
    raw = UpstoxMarketFeedV3Client.build_subscribe_payload(["NSE_EQ|INE002A01018"], mode="ltpc")
    msg = json.loads(raw.decode("utf-8"))
    assert msg["method"] == "sub"
    assert msg["data"]["mode"] == "ltpc"
    assert msg["data"]["instrumentKeys"] == ["NSE_EQ|INE002A01018"]


def test_auth_expiry_stops_without_reconnect():
    client = UpstoxMarketFeedV3Client(token_provider=lambda: "expired_tok", enabled=True)
    r401 = MagicMock(status_code=401)
    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.get.return_value = r401

    with patch("core.data.feed_v3.httpx.Client", return_value=mock_http):
        with pytest.raises(MarketDataAuthError):
            asyncio.run(client.run_with_reconnect(["NSE_EQ|INE002A01018"], max_reconnects=3))
    assert client.reconnect_count == 0
