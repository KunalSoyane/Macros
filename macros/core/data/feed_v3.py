"""
core/data/feed_v3.py — Optional Upstox Market Data Feed V3 WebSocket client (LTPC mode).

Default OFF (settings.UPSTOX_WS_FEED_ENABLED = False). Does NOT replace the REST path.
Provides:
  - Authorization via GET /v3/feed/market-data-feed/authorize
  - Binary subscription payload for LTPC mode
  - Lightweight protobuf wire decoder for FeedResponse LTPC frames
  - Bounded reconnect with exponential backoff; stops on 401/403 token expiry
"""
from __future__ import annotations

import asyncio
import json
import logging
import struct
import uuid
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from config import settings
from core.data.client_upstox import MarketDataAuthError

logger = logging.getLogger(__name__)

UPSTOX_V3_FEED_AUTHORIZE_URL = "https://api.upstox.com/v3/feed/market-data-feed/authorize"


@dataclass
class LTPCTick:
    instrument_key: str
    ltp: float
    ltt_ms: int
    ltq: int
    cp: float


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
    raise ValueError("Truncated varint in protobuf payload")


def _skip_field(buf: bytes, pos: int, wire_type: int) -> int:
    if wire_type == 0:
        _, pos = _read_varint(buf, pos)
        return pos
    if wire_type == 1:
        return pos + 8
    if wire_type == 2:
        length, pos = _read_varint(buf, pos)
        return pos + length
    if wire_type == 5:
        return pos + 4
    raise ValueError(f"Unsupported protobuf wire_type={wire_type}")


def _decode_ltpc(buf: bytes) -> tuple[float, int, int, float]:
    """Decode Upstox V3 LTPC message: 1:ltp(double), 2:ltt(int64), 3:ltq(int64), 4:cp(double)."""
    ltp = 0.0
    ltt = 0
    ltq = 0
    cp = 0.0
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        field_no = tag >> 3
        wire_type = tag & 0x07
        if field_no == 1 and wire_type == 1:
            ltp = struct.unpack("<d", buf[pos : pos + 8])[0]
            pos += 8
        elif field_no == 2 and wire_type == 0:
            ltt, pos = _read_varint(buf, pos)
        elif field_no == 3 and wire_type == 0:
            ltq, pos = _read_varint(buf, pos)
        elif field_no == 4 and wire_type == 1:
            cp = struct.unpack("<d", buf[pos : pos + 8])[0]
            pos += 8
        else:
            pos = _skip_field(buf, pos, wire_type)
    return ltp, ltt, ltq, cp


def _decode_feed_ltpc(buf: bytes) -> tuple[float, int, int, float] | None:
    """Decode Feed message: field 1 is ltpc (length-delimited)."""
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        field_no = tag >> 3
        wire_type = tag & 0x07
        if field_no == 1 and wire_type == 2:
            length, pos = _read_varint(buf, pos)
            return _decode_ltpc(buf[pos : pos + length])
        pos = _skip_field(buf, pos, wire_type)
    return None


def decode_feed_response_ltpc(payload: bytes) -> dict[str, LTPCTick]:
    """
    Decode Upstox V3 FeedResponse protobuf bytes into {instrument_key: LTPCTick}.
    FeedResponse: field 2 is map<string, Feed> feeds (repeated length-delimited entry: 1=key, 2=Feed).
    """
    ticks: dict[str, LTPCTick] = {}
    pos = 0
    while pos < len(payload):
        tag, pos = _read_varint(payload, pos)
        field_no = tag >> 3
        wire_type = tag & 0x07
        if field_no == 2 and wire_type == 2:
            entry_len, pos = _read_varint(payload, pos)
            entry_end = pos + entry_len
            ep = pos
            key = ""
            feed_bytes = b""
            while ep < entry_end:
                etag, ep = _read_varint(payload, ep)
                efn = etag >> 3
                ewt = etag & 0x07
                if efn == 1 and ewt == 2:
                    klen, ep = _read_varint(payload, ep)
                    key = payload[ep : ep + klen].decode("utf-8", errors="replace")
                    ep += klen
                elif efn == 2 and ewt == 2:
                    flen, ep = _read_varint(payload, ep)
                    feed_bytes = payload[ep : ep + flen]
                    ep += flen
                else:
                    ep = _skip_field(payload, ep, ewt)
            if key and feed_bytes:
                ltpc = _decode_feed_ltpc(feed_bytes)
                if ltpc is not None:
                    ticks[key] = LTPCTick(key, *ltpc)
            pos = entry_end
        else:
            pos = _skip_field(payload, pos, wire_type)
    return ticks


class UpstoxMarketFeedV3Client:
    """Optional Upstox V3 WebSocket market data client (default OFF)."""

    def __init__(
        self,
        token_provider: Callable[[], str | None],
        enabled: bool | None = None,
        on_tick: Callable[[LTPCTick], None] | None = None,
    ) -> None:
        self.token_provider = token_provider
        self.enabled = (
            bool(enabled)
            if enabled is not None
            else bool(getattr(settings, "UPSTOX_WS_FEED_ENABLED", False))
        )
        self.on_tick = on_tick
        self.latest_ticks: dict[str, LTPCTick] = {}
        self.reconnect_count: int = 0

    def authorize(self) -> str:
        """Call GET /v3/feed/market-data-feed/authorize and return authorized WSS URI."""
        if not self.enabled:
            raise RuntimeError("UpstoxMarketFeedV3Client is disabled (UPSTOX_WS_FEED_ENABLED=false)")
        token = self.token_provider()
        if not token or token.startswith("paper_"):
            raise MarketDataAuthError(401, "WS_FEED_V3")
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(
                UPSTOX_V3_FEED_AUTHORIZE_URL,
                headers={"Accept": "application/json", "Authorization": f"Bearer {token}"},
            )
        if resp.status_code in (401, 403):
            raise MarketDataAuthError(resp.status_code, "WS_FEED_V3")
        resp.raise_for_status()
        data = resp.json().get("data", {})
        uri = data.get("authorizedRedirectUri") or data.get("authorized_redirect_uri")
        if not uri:
            raise RuntimeError("Upstox V3 authorize response missing authorizedRedirectUri")
        return str(uri)

    @staticmethod
    def build_subscribe_payload(instrument_keys: list[str], mode: str = "ltpc") -> bytes:
        """Build binary JSON subscription frame expected by Upstox V3 WebSocket."""
        msg = {
            "guid": str(uuid.uuid4()),
            "method": "sub",
            "data": {"mode": mode, "instrumentKeys": instrument_keys},
        }
        return json.dumps(msg).encode("utf-8")

    async def stream_once(self, instrument_keys: list[str], max_messages: int | None = None) -> int:
        """Connect, subscribe in LTPC mode, and decode incoming frames."""
        import websockets

        wss_url = self.authorize()
        count = 0
        async with websockets.connect(wss_url) as ws:
            await ws.send(self.build_subscribe_payload(instrument_keys, mode="ltpc"))
            async for raw in ws:
                if isinstance(raw, bytes):
                    ticks = decode_feed_response_ltpc(raw)
                    for tick in ticks.values():
                        self.latest_ticks[tick.instrument_key] = tick
                        if self.on_tick:
                            self.on_tick(tick)
                count += 1
                if max_messages is not None and count >= max_messages:
                    break
        return count

    async def run_with_reconnect(
        self,
        instrument_keys: list[str],
        max_reconnects: int = 3,
        max_messages_per_conn: int | None = None,
    ) -> None:
        """Reconnect with bounded backoff; stop immediately on MarketDataAuthError."""
        for attempt in range(max_reconnects + 1):
            try:
                await self.stream_once(instrument_keys, max_messages=max_messages_per_conn)
                return
            except MarketDataAuthError:
                logger.error("Upstox V3 WS token expired/unauthorized — stopping feed")
                raise
            except Exception as exc:
                if attempt >= max_reconnects:
                    raise
                self.reconnect_count += 1
                delay = min(10.0, 0.5 * (2**attempt))
                logger.warning("Upstox V3 WS disconnected (%s) — reconnecting in %.1fs", exc, delay)
                await asyncio.sleep(delay)
