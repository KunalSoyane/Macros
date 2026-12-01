"""
core/data/client_upstox.py — Upstox market data client for historical and intraday candles.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import logging
import time
from typing import Any
import zoneinfo

import httpx
import redis

from config import settings
from core.data.instruments import resolve_instrument_key
from core.data.validator import CandleData, CandleValidator
from login.upstox_login import UPSTOX_TOKEN_REDIS_KEY, get_redis_client

logger = logging.getLogger(__name__)

UPSTOX_V2_BASE = "https://api.upstox.com/v2"


class MarketDataAuthError(Exception):
    """Upstox returned 401/403 — systemic, freeze new entries."""

    def __init__(self, status_code: int, symbol: str) -> None:
        self.status_code = status_code
        self.symbol = symbol
        super().__init__(f"Upstox auth error {status_code} for {symbol}")


class MarketDataUnreachableError(Exception):
    """Network/timeout talking to Upstox."""

    def __init__(self, symbol: str, cause: str) -> None:
        self.symbol = symbol
        self.cause = cause
        super().__init__(f"Upstox unreachable for {symbol}: {cause}")


def _raise_for_upstox_status(status_code: int, symbol: str, body: str) -> None:
    if status_code in (401, 403):
        raise MarketDataAuthError(status_code, symbol)
    logger.warning("Upstox API returned status %d for %s: %s", status_code, symbol, body)


class UpstoxDataClient:
    """Fetches historical and intraday candles from Upstox V2 API."""

    def __init__(self, redis_client: redis.Redis | None = None) -> None:
        self.redis_client = redis_client or get_redis_client()
        self.validator = CandleValidator()
        self._timings_cache: dict[str, tuple[str, list[dict[str, Any]] | None]] = {}
        self._holidays_cache: tuple[str, list[dict[str, Any]]] | None = None
        self.last_fetch_meta: dict[str, dict[str, Any]] = {}
        self.calendar_time_sec_cycle: float = 0.0

    @staticmethod
    def _redact_body_prefix(body: str, limit: int = 200) -> str:
        import re
        redacted = re.sub(r"(Bearer\s+)[A-Za-z0-9._\-]+", r"\1<REDACTED>", body or "")
        return redacted[:limit]

    def get_last_fetch_meta(self, symbol: str) -> dict[str, Any]:
        return self.last_fetch_meta.get(
            symbol,
            {"endpoint": "unknown", "http_status": None, "body_prefix": "", "attempt": 0},
        )

    def reset_cycle_calendar_stats(self) -> None:
        self.calendar_time_sec_cycle = 0.0

    def _get_with_retry(
        self,
        url: str,
        headers: dict[str, str],
        symbol: str,
        max_attempts: int = 3,
        timeout: float = 10.0,
    ) -> httpx.Response:
        """Bounded GET with exponential backoff and Retry-After support on 429/5xx."""
        last_exc: Exception | None = None
        endpoint = url.split("?")[0]
        for attempt in range(max_attempts):
            try:
                with httpx.Client(timeout=timeout) as client:
                    resp = client.get(url, headers=headers)
                self.last_fetch_meta[symbol] = {
                    "endpoint": endpoint,
                    "http_status": resp.status_code,
                    "body_prefix": self._redact_body_prefix(resp.text, 200),
                    "attempt": attempt + 1,
                }
                if resp.status_code in (401, 403):
                    raise MarketDataAuthError(resp.status_code, symbol)
                if resp.status_code == 429 or 500 <= resp.status_code < 600:
                    if attempt < max_attempts - 1:
                        retry_after = resp.headers.get("Retry-After")
                        try:
                            delay = min(5.0, max(0.1, float(retry_after))) if retry_after else (0.5 * (2**attempt))
                        except ValueError:
                            delay = 0.5 * (2**attempt)
                        logger.warning(
                            "Upstox HTTP %d for %s (attempt %d/%d) — retrying in %.2fs",
                            resp.status_code, symbol, attempt + 1, max_attempts, delay,
                        )
                        time.sleep(delay)
                        continue
                return resp
            except (MarketDataAuthError, MarketDataUnreachableError):
                raise
            except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError) as exc:
                last_exc = exc
                self.last_fetch_meta[symbol] = {
                    "endpoint": endpoint,
                    "http_status": "NET_ERR",
                    "body_prefix": self._redact_body_prefix(str(exc), 200),
                    "attempt": attempt + 1,
                }
                if attempt < max_attempts - 1:
                    delay = 0.5 * (2**attempt)
                    logger.warning(
                        "Upstox network error for %s (attempt %d/%d): %s — retrying in %.2fs",
                        symbol, attempt + 1, max_attempts, exc, delay,
                    )
                    time.sleep(delay)
                    continue
                raise MarketDataUnreachableError(symbol, str(exc)) from exc
        raise MarketDataUnreachableError(symbol, str(last_exc or "exhausted retries"))

    def get_access_token(self) -> str | None:
        """Fetch active daily access token from Redis, with fallback to environment variable."""
        token = None
        if self.redis_client:
            try:
                token = self.redis_client.get(UPSTOX_TOKEN_REDIS_KEY)
            except Exception:
                token = None

        if not token:
            import os
            token = os.getenv("UPSTOX_ACCESS_TOKEN")
            if token and self.redis_client:
                try:
                    from login.upstox_login import calculate_eod_ttl_seconds
                    self.redis_client.setex(UPSTOX_TOKEN_REDIS_KEY, calculate_eod_ttl_seconds(), token)
                except Exception:
                    pass
        return token

    def fetch_historical_candles(
        self,
        instrument_key: str | None,
        symbol: str,
        from_date: datetime,
        to_date: datetime,
        interval: str = "1minute",
    ) -> list[CandleData]:
        """
        Fetch historical candles from Upstox.
        Endpoint: /v2/historical-candle/{instrument_key}/{interval}/{to_date}/{from_date}
        Note: Upstox V2 API supports intervals: 1minute, 30minute, day, week, month.
        """
        if not instrument_key or not instrument_key.startswith("NSE_EQ|INE"):
            try:
                instrument_key = resolve_instrument_key(symbol)
            except Exception as r_err:
                logger.warning("Could not resolve ISIN instrument key for %s: %s", symbol, r_err)
                instrument_key = instrument_key or f"NSE_EQ|{symbol}"

        # Normalize interval to Upstox V2 supported strings
        if interval in ("1m", "1min", "1minute"):
            api_interval = "1minute"
        elif interval in ("30m", "30min", "30minute"):
            api_interval = "30minute"
        elif interval in ("1d", "day", "daily"):
            api_interval = "day"
        else:
            api_interval = "1minute"

        token = self.get_access_token()
        headers = {
            "Accept": "application/json",
        }
        if token and not token.startswith("paper_"):
            headers["Authorization"] = f"Bearer {token}"

        to_str = to_date.strftime("%Y-%m-%d")
        from_str = from_date.strftime("%Y-%m-%d")
        url = f"{UPSTOX_V2_BASE}/historical-candle/{instrument_key}/{api_interval}/{to_str}/{from_str}"

        try:
            resp = self._get_with_retry(url, headers, symbol, timeout=10.0)
            if resp.status_code == 200:
                data = resp.json().get("data", {}).get("candles", [])
                candles: list[CandleData] = []
                for row in data:
                    ts = datetime.fromisoformat(row[0])
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    candles.append(
                        CandleData(
                            symbol=symbol,
                            ts=ts,
                            open=float(row[1]),
                            high=float(row[2]),
                            low=float(row[3]),
                            close=float(row[4]),
                            volume=float(row[5]),
                            interval="1m" if api_interval == "1minute" else api_interval,
                            source="upstox_hist",
                        )
                    )
                candles.sort(key=lambda c: c.ts)
                return self.validator.validate_series(candles)
            _raise_for_upstox_status(resp.status_code, symbol, resp.text)
        except (MarketDataAuthError, MarketDataUnreachableError):
            raise
        except Exception as exc:
            logger.warning("Upstox historical candles query error for %s: %s", symbol, exc)

        # In dev mode ONLY, generate synthetic candles
        if settings.MACROS_ENV == "dev":
            return self._generate_synthetic_historical_candles(symbol, from_date, to_date)

        return []

    def fetch_intraday_candles(
        self,
        instrument_key: str | None = None,
        symbol: str = "",
    ) -> list[CandleData]:
        """
        Fetch today's intraday 1-minute candles from Upstox.
        Endpoint: /v2/historical-candle/intraday/{instrument_key}/1minute
        """
        if not instrument_key or not instrument_key.startswith("NSE_EQ|INE"):
            try:
                instrument_key = resolve_instrument_key(symbol)
            except Exception as r_err:
                logger.warning("Could not resolve ISIN instrument key for %s: %s", symbol, r_err)
                instrument_key = instrument_key or f"NSE_EQ|{symbol}"

        url = f"{UPSTOX_V2_BASE}/historical-candle/intraday/{instrument_key}/1minute"
        token = self.get_access_token()
        headers = {"Accept": "application/json"}
        if token and not token.startswith("paper_"):
            headers["Authorization"] = f"Bearer {token}"

        try:
            resp = self._get_with_retry(url, headers, symbol, timeout=10.0)
            if resp.status_code == 200:
                data = resp.json().get("data", {}).get("candles", [])
                candles: list[CandleData] = []
                for row in data:
                    ts = datetime.fromisoformat(row[0])
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=timezone.utc)
                    candles.append(
                        CandleData(
                            symbol=symbol,
                            ts=ts,
                            open=float(row[1]),
                            high=float(row[2]),
                            low=float(row[3]),
                            close=float(row[4]),
                            volume=float(row[5]),
                            interval="1m",
                            source="upstox_live",
                        )
                    )
                candles.sort(key=lambda c: c.ts)
                return self.validator.validate_series(candles)
            _raise_for_upstox_status(resp.status_code, symbol, resp.text)
        except (MarketDataAuthError, MarketDataUnreachableError):
            raise
        except Exception as exc:
            logger.warning("Upstox intraday request error for %s: %s", symbol, exc)

        if settings.MACROS_ENV == "dev":
            now = datetime.now(timezone.utc)
            return self._generate_synthetic_historical_candles(symbol, now - timedelta(days=1), now)

        return []

    def fetch_market_holidays(self) -> list[dict[str, Any]]:
        """Fetch Upstox market holidays (GET /v2/market/holidays), cached per IST day."""
        t0 = time.perf_counter()
        ist = zoneinfo.ZoneInfo("Asia/Kolkata")
        today_str = datetime.now(timezone.utc).astimezone(ist).date().isoformat()
        if self._holidays_cache and self._holidays_cache[0] == today_str:
            self.calendar_time_sec_cycle += time.perf_counter() - t0
            return self._holidays_cache[1]
        token = self.get_access_token()
        if not token or token.startswith("paper_"):
            self.calendar_time_sec_cycle += time.perf_counter() - t0
            return []
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        try:
            resp = self._get_with_retry(
                f"{UPSTOX_V2_BASE}/market/holidays",
                headers,
                "MARKET_HOLIDAYS",
                max_attempts=1,
                timeout=1.5,
            )
            if resp.status_code == 200:
                data = resp.json().get("data", []) or []
                self._holidays_cache = (today_str, data)
                self.calendar_time_sec_cycle += time.perf_counter() - t0
                return data
        except Exception as exc:
            logger.debug("Upstox market/holidays error (fast fallback): %s", exc)
        self._holidays_cache = (today_str, [])
        self.calendar_time_sec_cycle += time.perf_counter() - t0
        return []

    def fetch_market_timings(self, session_date: date) -> list[dict[str, Any]] | None:
        """Fetch Upstox market timings for a date (GET /v2/market/timings/{date}), cached per IST day."""
        t0 = time.perf_counter()
        ist = zoneinfo.ZoneInfo("Asia/Kolkata")
        today_str = datetime.now(timezone.utc).astimezone(ist).date().isoformat()
        d_str = session_date.isoformat()
        cached = self._timings_cache.get(d_str)
        if cached is not None and cached[0] == today_str:
            self.calendar_time_sec_cycle += time.perf_counter() - t0
            return cached[1]
        token = self.get_access_token()
        if not token or token.startswith("paper_"):
            self.calendar_time_sec_cycle += time.perf_counter() - t0
            return None
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        try:
            resp = self._get_with_retry(
                f"{UPSTOX_V2_BASE}/market/timings/{d_str}",
                headers,
                f"TIMINGS_{d_str}",
                max_attempts=1,
                timeout=1.5,
            )
            if resp.status_code == 200:
                data = resp.json().get("data", []) or []
                self._timings_cache[d_str] = (today_str, data)
                self.calendar_time_sec_cycle += time.perf_counter() - t0
                return data
        except Exception as exc:
            logger.debug("Upstox market/timings/%s error (fast fallback): %s", d_str, exc)
        # Cache failure for today's IST day so subsequent symbols fall back in 0ms without stalling run_cycle
        self._timings_cache[d_str] = (today_str, None)
        self.calendar_time_sec_cycle += time.perf_counter() - t0
        return None

    def fetch_market_status(self, exchange: str = "NSE") -> dict[str, Any] | None:
        """Fetch live exchange status (GET /v2/market/status/{exchange})."""
        token = self.get_access_token()
        if not token or token.startswith("paper_"):
            return None
        headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
        try:
            resp = self._get_with_retry(
                f"{UPSTOX_V2_BASE}/market/status/{exchange}", headers, f"STATUS_{exchange}", timeout=10.0
            )
            if resp.status_code == 200:
                return resp.json().get("data")
        except Exception as exc:
            logger.debug("Upstox market/status/%s error: %s", exchange, exc)
        return None

    def is_regular_nse_session(self, session_date: date) -> bool | None:
        """
        Return True if session_date is a regular NSE equity session (opens 09:15 IST, >= 360 min),
        False if holiday/weekend/special short session (e.g. Muhurat), or None if API unavailable.
        """
        timings = self.fetch_market_timings(session_date)
        if timings is None:
            return None
        nse_entry = next((t for t in timings if str(t.get("exchange", "")).upper() == "NSE"), None)
        if not nse_entry:
            return False
        start_ms = nse_entry.get("start_time")
        end_ms = nse_entry.get("end_time")
        if not start_ms or not end_ms:
            return False
        ist = zoneinfo.ZoneInfo("Asia/Kolkata")
        start_ist = datetime.fromtimestamp(float(start_ms) / 1000.0, tz=timezone.utc).astimezone(ist)
        duration_min = (float(end_ms) - float(start_ms)) / 60000.0
        return start_ist.hour == 9 and start_ist.minute == 15 and duration_min >= 360.0

    def _generate_synthetic_historical_candles(
        self,
        symbol: str,
        from_date: datetime,
        to_date: datetime,
    ) -> list[CandleData]:
        """Generate realistic synthetic 5-minute candles for paper trading & backtesting in dev only."""
        if settings.MACROS_ENV != "dev":
            raise RuntimeError(
                f"Synthetic market data is strictly forbidden when MACROS_ENV != 'dev' (current: {settings.MACROS_ENV})"
            )
        logger.info("Generating realistic synthetic 5m candles for %s from %s to %s", symbol, from_date.date(), to_date.date())

        # Base prices for known symbols
        base_prices = {
            "RELIANCE": 1280.0,
            "TCS": 3950.0,
            "INFY": 1820.0,
            "HDFCBANK": 1720.0,
        }
        current_price = base_prices.get(symbol, 1000.0)
        candles: list[CandleData] = []

        # Iterate days
        curr = from_date
        import numpy as np

        np.random.seed(hash(symbol) % (2**32 - 1))

        while curr <= to_date:
            # Skip weekends (5=Saturday, 6=Sunday)
            if curr.weekday() < 5:
                # 09:15 to 15:30 IST (75 five-minute bars per day)
                for bar in range(75):
                    bar_minute = 15 + bar * 5
                    bar_hour = 9 + (bar_minute // 60)
                    bar_min = bar_minute % 60
                    ts = curr.replace(hour=bar_hour, minute=bar_min, second=0, microsecond=0, tzinfo=timezone.utc)

                    pct_move = np.random.normal(0.0001, 0.002)
                    open_price = current_price
                    close_price = max(1.0, round(open_price * (1.0 + pct_move), 2))
                    high_price = max(open_price, close_price) + round(abs(np.random.normal(0, 0.001 * open_price)), 2)
                    low_price = min(open_price, close_price) - round(abs(np.random.normal(0, 0.001 * open_price)), 2)
                    volume = max(100.0, round(float(np.random.exponential(5000.0)), 0))

                    current_price = close_price
                    candles.append(
                        CandleData(
                            symbol=symbol,
                            ts=ts,
                            open=open_price,
                            high=high_price,
                            low=low_price,
                            close=close_price,
                            volume=volume,
                            interval="5m",
                            source="upstox_sim",
                        )
                    )
            curr += timedelta(days=1)

        return self.validator.validate_series(candles)
