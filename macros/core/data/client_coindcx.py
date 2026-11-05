"""
core/data/client_coindcx.py — CoinDCX public market data client for crypto candles.

Data provenance rules (Step 0):
- Candles from the live CoinDCX API carry source="coindcx".
- Candles generated in dev-only mode carry source="coindcx_dev_sim".
- source="coindcx" is NEVER assigned to simulated data.
- Outside MACROS_ENV=="dev", a feed failure returns [] (the caller continues/skips).
  No synthetic fallback is used in paper or live mode.
- Dev-mode generator uses numpy.default_rng seeded by zlib.crc32(symbol.encode())
  — per-symbol stable seed, never np.random.seed() globally.
"""

from __future__ import annotations

import logging
import zlib
from datetime import datetime, timedelta, timezone

import httpx

from config import settings
from core.data.validator import CandleData, CandleValidator

logger = logging.getLogger(__name__)

COINDCX_PUBLIC_BASE = "https://public.coindcx.com"

# Approximate USD baseline prices used ONLY in dev-mode simulation.
# These are static seeds for the RNG — they must never reach paper/live.
_DEV_BASELINE_PRICES: dict[str, float] = {
    "BTCUSDT": 91000.0,
    "ETHUSDT": 3300.0,
    "SOLUSDT": 185.0,
    "BNBUSDT": 590.0,
    "XRPUSDT": 0.52,
    "DOGEUSDT": 0.14,
}


class CoinDCXFeedError(Exception):
    """Raised when the CoinDCX feed returns an error or is unreachable."""

    def __init__(self, symbol: str, reason: str) -> None:
        self.symbol = symbol
        self.reason = reason
        super().__init__(f"CoinDCX feed error for {symbol}: {reason}")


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

        Returns:
          - Live candles (source="coindcx") on success.
          - Dev-only simulated candles (source="coindcx_dev_sim") in MACROS_ENV=="dev"
            when the HTTP call fails.
          - [] in paper/live mode on any failure (raises CoinDCXFeedError so caller
            can log and skip the symbol; never returns synthetic data).
        """
        url = f"{COINDCX_PUBLIC_BASE}/market_data/candles"
        params = {
            "pair": pair,
            "interval": "5m",
            "limit": limit,
        }
        fetch_error: str | None = None
        try:
            with httpx.Client(timeout=10.0) as client:
                resp = client.get(url, params=params)
                if resp.status_code == 200:
                    raw_candles = resp.json()
                    candles: list[CandleData] = []
                    # CoinDCX format: [{"open": ..., "high": ..., "low": ..., "close": ..., "volume": ..., "time": ...}]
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
                                source="coindcx",   # True provenance: live API
                            )
                        )
                    return self.validator.validate_series(candles)
                else:
                    fetch_error = f"HTTP {resp.status_code}"
                    logger.debug("CoinDCX public API returned %d for %s: %s", resp.status_code, symbol, resp.text)
        except Exception as exc:
            fetch_error = str(exc)
            logger.debug("CoinDCX candle fetch error for %s: %s", symbol, exc)

        # ── Dev-only fallback ─────────────────────────────────────────────────
        # In dev mode: generate realistic per-symbol simulation (never in paper/live).
        if settings.MACROS_ENV == "dev":
            logger.info(
                "CoinDCX feed unavailable for %s in dev mode (%s); generating dev simulation.",
                symbol, fetch_error or "empty response",
            )
            return self._generate_dev_candles(symbol, count=limit)

        # ── Paper / Live: raise typed error so caller skips the symbol ────────
        reason = fetch_error or "empty response (HTTP 200 with no data)"
        raise CoinDCXFeedError(symbol=symbol, reason=reason)

    def _generate_dev_candles(
        self,
        symbol: str,
        count: int = 100,
    ) -> list[CandleData]:
        """
        Dev-only: generate per-symbol synthetic 5m candles.

        Uses numpy.default_rng seeded by zlib.crc32(symbol.encode()) — stable,
        per-symbol, and never touches the global numpy random state.
        source is explicitly "coindcx_dev_sim" to prevent confusion with live data.
        """
        import numpy as np

        # Per-symbol stable seed — never np.random.seed() globally
        seed = zlib.crc32(symbol.encode()) & 0xFFFFFFFF
        rng = np.random.default_rng(seed)

        # Per-symbol baseline price from known dev constants, else 100.0
        current_price = _DEV_BASELINE_PRICES.get(symbol, 100.0)
        now = datetime.now(timezone.utc)
        start_time = now - timedelta(minutes=count * 5)
        candles: list[CandleData] = []

        for i in range(count):
            ts = start_time + timedelta(minutes=i * 5)
            pct_move = rng.normal(0.00005, 0.003)
            open_price = current_price
            close_price = max(0.0001, round(open_price * (1.0 + pct_move), 6))
            high_price = max(open_price, close_price) + abs(float(rng.normal(0, 0.0015 * open_price)))
            low_price = min(open_price, close_price) - abs(float(rng.normal(0, 0.0015 * open_price)))
            volume = max(0.001, float(rng.exponential(25.0)))

            current_price = close_price
            candles.append(
                CandleData(
                    symbol=symbol,
                    ts=ts,
                    open=round(open_price, 6),
                    high=round(high_price, 6),
                    low=round(low_price, 6),
                    close=round(close_price, 6),
                    volume=round(volume, 6),
                    interval="5m",
                    source="coindcx_dev_sim",   # Never "coindcx" — true provenance
                )
            )

        return self.validator.validate_series(candles)
