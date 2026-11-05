"""
core/data/collector.py — Ingestion coordinator for historical and intraday market candles.

Definition of Done for Phase 1:
- 1 month of 5-min candles for a test symbol list stored in Postgres.
- Redis cache populated for hot algorithmic queries.
- Staleness alert check functional.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any

import redis
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from config import settings
from core.data.client_coindcx import CoinDCXDataClient
from core.data.client_upstox import UpstoxDataClient
from core.data.db import get_db_session
from core.data.models import AuditLog, Candle, Instrument
from core.data.validator import CandleData, CandleValidator
from login.upstox_login import get_redis_client

logger = logging.getLogger(__name__)

# Test universe for Phase 1
DEFAULT_TEST_SYMBOLS = [
    {"symbol": "RELIANCE", "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY"},
    {"symbol": "TCS", "exchange": "NSE", "segment": "EQUITY", "sector": "TECHNOLOGY"},
    {"symbol": "INFY", "exchange": "NSE", "segment": "EQUITY", "sector": "TECHNOLOGY"},
    {"symbol": "HDFCBANK", "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE"},
    {"symbol": "BTCUSDT", "exchange": "COINDCX", "segment": "CRYPTO", "sector": "CRYPTO"},
]


class MarketDataCollector:
    """Coordinates fetching, validating, and persisting market candles."""

    def __init__(self, redis_client: redis.Redis | None = None) -> None:
        self.r = redis_client or get_redis_client()
        self.upstox_client = UpstoxDataClient(redis_client=self.r)
        self.coindcx_client = CoinDCXDataClient()
        self.validator = CandleValidator()

    def seed_instruments(self) -> dict[str, int]:
        """
        Ensure test instruments exist in the database.
        Returns mapping of symbol -> instrument_id.
        """
        mapping: dict[str, int] = {}
        with get_db_session() as session:
            for item in DEFAULT_TEST_SYMBOLS:
                stmt = select(Instrument).where(Instrument.symbol == item["symbol"])
                inst = session.scalars(stmt).first()
                if not inst:
                    inst = Instrument(
                        symbol=item["symbol"],
                        exchange=item["exchange"],
                        segment=item["segment"],
                        sector=item.get("sector"),
                        lot_size=1,
                        tick_size=0.05,
                        is_active=True,
                    )
                    session.add(inst)
                    session.flush()
                mapping[inst.symbol] = inst.id
        logger.info("Instruments seeded successfully: %s", mapping)
        return mapping

    def seed_instruments_list(self, items: list[dict[str, Any]]) -> dict[str, int]:
        """Ensure the given instrument dicts exist; returns symbol -> id."""
        mapping: dict[str, int] = {}
        with get_db_session() as session:
            for item in items:
                stmt = select(Instrument).where(Instrument.symbol == item["symbol"])
                inst = session.scalars(stmt).first()
                if not inst:
                    inst = Instrument(
                        symbol=item["symbol"],
                        exchange=item.get("exchange", "NSE"),
                        segment=item.get("segment", "EQUITY"),
                        sector=item.get("sector"),
                        lot_size=1,
                        tick_size=0.05,
                        is_active=True,
                    )
                    session.add(inst)
                    session.flush()
                mapping[inst.symbol] = inst.id
        return mapping

    def backfill_warmup_1m(
        self,
        instruments: list[dict[str, Any]],
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """
        Fetch and store 1-minute candles for warm-up. Idempotent per IST date.
        Called at process start (including mid-session) and while market is closed
        before the next open. ingest_symbol_candles is not otherwise scheduled.
        """
        from config import BACKFILL_INTERVAL, WARMUP_SESSIONS
        from core.data.warmup import session_date_ist

        today = session_date_ist(now or datetime.now(timezone.utc))
        flag = f"macros:warmup:backfill:{today.isoformat()}"
        try:
            if self.r.get(flag):
                logger.info("Warm-up 1m backfill already completed for %s", today.isoformat())
                return {"status": "skipped", "date": today.isoformat()}
        except Exception as exc:
            logger.debug("Backfill flag read failed: %s", exc)

        days = max(10, WARMUP_SESSIONS * 4)
        mapping = self.seed_instruments_list(instruments)
        counts: dict[str, int] = {}
        for symbol, inst_id in mapping.items():
            if str(symbol).endswith("USDT"):
                continue
            counts[symbol] = self.ingest_symbol_candles(symbol, inst_id, days=days)
        try:
            self.r.set(flag, "1", ex=60 * 60 * 48)
        except Exception as exc:
            logger.debug("Backfill flag write failed: %s", exc)
        logger.info(
            "Warm-up 1m backfill complete date=%s interval=%s symbols=%d",
            today.isoformat(),
            BACKFILL_INTERVAL,
            len(counts),
        )
        return {"status": "ok", "date": today.isoformat(), "counts": counts}

    def ingest_symbol_candles(
        self,
        symbol: str,
        instrument_id: int,
        days: int = 30,
    ) -> int:
        """
        Fetch, validate, and store 5-minute candles for the given symbol over the last N days.
        Returns count of candles inserted.
        """
        now = datetime.now(timezone.utc)
        from_date = now - timedelta(days=days)

        # 1. Fetch candles from appropriate data client
        if symbol == "BTCUSDT":
            count = days * 288  # 288 5m bars per day
            candles = self.coindcx_client.fetch_candles(pair="B-BTC_USDT", symbol=symbol, limit=count)
        else:
            candles = self.upstox_client.fetch_historical_candles(
                instrument_key=None,
                symbol=symbol,
                from_date=from_date,
                to_date=now,
                interval="1minute",
            )

        if not candles:
            logger.warning("No candles returned for symbol %s", symbol)
            return 0

        # 2. Strict validation
        valid_candles = self.validator.validate_series(candles)
        logger.info("Validated %d / %d candles for %s", len(valid_candles), len(candles), symbol)

        if not valid_candles:
            return 0

        # 3. Bulk insert to PostgreSQL with ON CONFLICT DO NOTHING
        rows_inserted = 0
        with get_db_session() as session:
            # Batch upsert
            for chunk_start in range(0, len(valid_candles), 1000):
                chunk = valid_candles[chunk_start : chunk_start + 1000]
                values = [
                    {
                        "instrument_id": instrument_id,
                        "ts": c.ts,
                        "open": c.open,
                        "high": c.high,
                        "low": c.low,
                        "close": c.close,
                        "volume": c.volume,
                        "interval": c.interval,
                        "source": c.source,
                    }
                    for c in chunk
                ]
                stmt = insert(Candle).values(values)
                stmt = stmt.on_conflict_do_nothing(
                    constraint="uq_candle_instrument_ts_interval"
                )
                res = session.execute(stmt)
                rows_inserted += (res.rowcount if res.rowcount is not None and res.rowcount >= 0 else len(chunk))

        # 4. Cache latest 100 5m candles into Redis for hot lookup
        if symbol == "BTCUSDT":
            cache_candles = sorted(valid_candles, key=lambda c: c.ts)[-100:]
        else:
            from core.data.resampler import resample_1m_to_timeframe
            resampled_5m = resample_1m_to_timeframe(valid_candles, timeframe="5m", exclude_in_progress=False)
            cache_candles = sorted(resampled_5m, key=lambda c: c.ts)[-100:]

        cache_key = f"candles:5m:{symbol}"
        serialized = json.dumps(
            [
                {
                    "ts": c.ts.isoformat(),
                    "open": c.open,
                    "high": c.high,
                    "low": c.low,
                    "close": c.close,
                    "volume": c.volume,
                }
                for c in cache_candles
            ]
        )
        self.r.setex(cache_key, 86400, serialized)  # 24 hour TTL

        # 5. Record in audit_log
        with get_db_session() as session:
            session.add(
                AuditLog(
                    actor="market_collector",
                    action="candles_ingested",
                    payload={"symbol": symbol, "candles_count": len(valid_candles), "days": days},
                    status="SUCCESS",
                )
            )

        return len(valid_candles)

    def run_full_ingestion(self, days: int = 30) -> dict[str, int]:
        """Run full 30-day ingestion for all symbols in the test universe."""
        logger.info("Starting Phase 1 candle ingestion for %d days across test symbols...", days)
        mapping = self.seed_instruments()
        results: dict[str, int] = {}
        for symbol, inst_id in mapping.items():
            count = self.ingest_symbol_candles(symbol, inst_id, days=days)
            results[symbol] = count
            logger.info("Ingestion completed for %s: %d candles stored.", symbol, count)
        return results

    def verify_staleness_monitoring(self) -> dict[str, Any]:
        """Check all test feeds for staleness and return status report."""
        mapping = self.seed_instruments()
        status_report: dict[str, Any] = {}
        now = datetime.now(timezone.utc)

        with get_db_session() as session:
            for symbol, inst_id in mapping.items():
                stmt = (
                    select(Candle.ts)
                    .where(Candle.instrument_id == inst_id)
                    .order_by(Candle.ts.desc())
                    .limit(1)
                )
                latest_ts = session.scalars(stmt).first()
                if not latest_ts:
                    status_report[symbol] = {"is_stale": True, "reason": "No candles present"}
                    continue

                is_crypto = (symbol == "BTCUSDT")
                is_stale, reason = self.validator.check_staleness(
                    latest_ts=latest_ts,
                    now_utc=now,
                    is_crypto=is_crypto,
                )
                status_report[symbol] = {
                    "latest_candle_ts": latest_ts.isoformat(),
                    "is_stale": is_stale,
                    "reason": reason,
                }

        return status_report
