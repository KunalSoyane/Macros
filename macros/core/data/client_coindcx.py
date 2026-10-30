"""
core/data/client_coindcx.py — CoinDCX public market data client for crypto candles.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any

import httpx

from config import settings
from core.data.validator import CandleData, CandleValidator

logger = logging.getLogger(__name__)

COINDCX_PUBLIC_BASE = "https://public.coindcx.com"


class CoinDCXDataClient:
    """Fetches public market candles from CoinDCX API (no API key required for public market data)."""

    def __init__(self) -> None:
        self.validator = CandleValidator()

    def fetch_candles(
        self,
        pair: str = "B-BTC_USDT",
        symbol: str = "BTCUSDT",
        limit: int = 500,
    ) -> list[CandleData]:
        """
        Fetch public crypto candles from CoinDCX.
        Endpoint: /market_data/candles?pair={pair}&interval=5m&limit={limit}
        """
        url = f"{COINDCX_PUBLIC_BASE}/market_data/candles"
        params = {
            "pair": pair,
            "interval": "5m",
            "limit": limit,
        }
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(url, params=params)
                if resp.status_code == 200:
                    raw_candles = resp.json()
                    candles: list[CandleData] = []
                    # CoinDCX format typically: [{"open": ..., "high": ..., "low": ..., "close": ..., "volume": ..., "time": ...}]
                    for item in raw_candles:
                        ts_val = item.get("time") or item.get("ts")
                        if isinstance(ts_val, (int, float)):
                            if ts_val > 1e11:  # milliseconds
                                ts = datetime.fromtimestamp(ts_val / 1000, tz=timezone.utc)
                            else:
                                ts = datetime.fromtimestamp(ts_val, tz=timezone.utc)
                        else:
                            ts = datetime.fromisoformat(str(ts_val)).replace(tzinfo=timezone.utc)

                        candles.append(
                            CandleData(
                                symbol=symbol,
                                ts=ts,
                                open=float(item["open"]),
                                high=float(item["high"]),
                                low=float(item["low"]),
                                close=float(item["close"]),
                                volume=float(item["volume"]),
                                interval="5m",
                                source="coindcx",
                            )
                        )
                    return self.validator.validate_series(candles)
                else:
                    logger.debug("CoinDCX public API returned %d: %s", resp.status_code, resp.text)
        except Exception as exc:
            logger.debug("CoinDCX candle fetch error: %s", exc)

        # In paper mode or when external network fails, return realistic simulated crypto candles
        if settings.is_paper():
            return self._generate_synthetic_crypto_candles(symbol, count=limit)

        return []

    def _generate_synthetic_crypto_candles(
        self,
        symbol: str,
        count: int = 288 * 30,  # 30 days of 5m candles (288 bars/day)
    ) -> list[CandleData]:
        """Generate realistic synthetic crypto 5m candles for paper mode (24/7)."""
        logger.info("Generating %d synthetic 5m candles for %s", count, symbol)
        import numpy as np

        np.random.seed(42)
        now = datetime.now(timezone.utc)
        current_price = 92000.0 if "BTC" in symbol else 3400.0
        candles: list[CandleData] = []

        start_time = now - timedelta(minutes=count * 5)

        for i in range(count):
            ts = start_time + timedelta(minutes=i * 5)
            pct_move = np.random.normal(0.00005, 0.003)
            open_price = current_price
            close_price = max(100.0, round(open_price * (1.0 + pct_move), 2))
            high_price = max(open_price, close_price) + round(abs(np.random.normal(0, 0.0015 * open_price)), 2)
            low_price = min(open_price, close_price) - round(abs(np.random.normal(0, 0.0015 * open_price)), 2)
            volume = max(0.1, round(float(np.random.exponential(25.0)), 3))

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
                    source="coindcx_sim",
                )
            )

        return self.validator.validate_series(candles)
