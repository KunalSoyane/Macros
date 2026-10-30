"""
core/data/client_upstox.py — Upstox market data client for historical and intraday candles.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any

import httpx
import redis

from config import settings
from core.data.validator import CandleData, CandleValidator
from login.upstox_login import UPSTOX_TOKEN_REDIS_KEY, get_redis_client

logger = logging.getLogger(__name__)

UPSTOX_V2_BASE = "https://api.upstox.com/v2"


class UpstoxDataClient:
    """Fetches historical and intraday candles from Upstox V2 API."""

    def __init__(self, redis_client: redis.Redis | None = None) -> None:
        self.redis_client = redis_client or get_redis_client()
        self.validator = CandleValidator()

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
        instrument_key: str,
        symbol: str,
        from_date: datetime,
        to_date: datetime,
        interval: str = "5minute",
    ) -> list[CandleData]:
        """
        Fetch historical candles from Upstox.
        Endpoint: /v2/historical-candle/{instrument_key}/{interval}/{to_date}/{from_date}
        """
        token = self.get_access_token()
        headers = {
            "Accept": "application/json",
        }
        if token and not token.startswith("paper_"):
            headers["Authorization"] = f"Bearer {token}"

        to_str = to_date.strftime("%Y-%m-%d")
        from_str = from_date.strftime("%Y-%m-%d")
        url = f"{UPSTOX_V2_BASE}/historical-candle/{instrument_key}/{interval}/{to_str}/{from_str}"

        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(url, headers=headers)
                if resp.status_code == 200:
                    data = resp.json().get("data", {}).get("candles", [])
                    # Upstox candle format: [timestamp_iso, open, high, low, close, volume, open_interest]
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
                                interval="5m" if "5" in interval else "1m",
                                source="upstox",
                            )
                        )
                    return self.validator.validate_series(candles)
                else:
                    logger.debug("Upstox API returned status %d: %s", resp.status_code, resp.text)
        except Exception as exc:
            logger.debug("Upstox historical candles query error: %s", exc)

        # In paper mode or when API returns non-200, generate realistic synthetic historical data
        if settings.is_paper():
            return self._generate_synthetic_historical_candles(symbol, from_date, to_date)

        return []

    def _generate_synthetic_historical_candles(
        self,
        symbol: str,
        from_date: datetime,
        to_date: datetime,
    ) -> list[CandleData]:
        """Generate realistic synthetic 5-minute candles for paper trading & backtesting."""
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
