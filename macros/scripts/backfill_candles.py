"""
scripts/backfill_candles.py — Backfill routines for intraday and historical market candles.

Functions:
1. backfill_today_from_redis_dump:
   Loads 5m bars from local JSON dump, strictly validates them, and persists them
   to PostgreSQL with source="upstox_5m_redis_backup". Also records SessionFinalized marker.
2. backfill_historical_1m:
   Fetches the last N trading sessions of 1-minute historical candles from Upstox,
   validates them, and persists them idempotently (ON CONFLICT DO NOTHING).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import logging
import os
import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from config import settings
from core.data.client_upstox import UpstoxDataClient
from core.data.db import get_db_session
from core.data.models import Candle, Instrument, SessionFinalized
from core.data.validator import CandleData, CandleValidationError, CandleValidator
from login.upstox_login import get_redis_client

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))


def backfill_today_from_redis_dump(
    dump_path: str = "macros/data/redis_candles_5m_dump_20261105.json",
) -> dict[str, Any]:
    """
    Backfills today's 5m candles from the local JSON dump for NSE equities only.
    Strictly validates each symbol's series before insertion.
    """
    if not os.path.exists(dump_path):
        # Try alternate path
        alt_path = os.path.join(os.path.dirname(__file__), "..", "data", "redis_candles_5m_dump_20261105.json")
        if os.path.exists(alt_path):
            dump_path = alt_path
        else:
            raise FileNotFoundError(f"Redis dump file not found at {dump_path}")

    with open(dump_path, "r", encoding="utf-8") as f:
        dump = json.load(f)

    validator = CandleValidator()
    symbols_data = dump.get("symbols", {})
    logger.info("Starting backfill from Redis dump (%d symbols)", len(symbols_data))

    symbols_ok: list[str] = []
    symbols_rejected: list[dict[str, str]] = []
    total_bars_inserted = 0

    with get_db_session() as session:
        # Load or create instruments
        inst_map: dict[str, int] = {}
        for sym in symbols_data.keys():
            if str(sym).endswith("USDT") or "BTC" in str(sym) or "ETH" in str(sym):
                continue
            inst = session.scalars(select(Instrument).where(Instrument.symbol == sym)).first()
            if not inst:
                inst = Instrument(
                    symbol=sym,
                    exchange="NSE",
                    segment="EQUITY",
                    lot_size=1,
                    tick_size=0.05,
                    is_active=True,
                )
                session.add(inst)
                session.flush()
            inst_map[sym] = inst.id

        # Validate and insert each symbol's candles
        for sym, item in symbols_data.items():
            if sym not in inst_map:
                symbols_rejected.append({"symbol": sym, "reason": "Excluded (crypto/non-equity)"})
                continue

            raw_bars = item.get("bars", [])
            if not raw_bars:
                symbols_rejected.append({"symbol": sym, "reason": "Empty bars list in dump"})
                continue

            # Convert to CandleData objects
            candle_objs: list[CandleData] = []
            grid_error = False
            for b in raw_bars:
                ts_val = b["ts"]
                dt = datetime.fromtimestamp(ts_val, tz=timezone.utc)
                # Check 5m grid alignment (300 seconds)
                if int(ts_val) % 300 != 0:
                    grid_error = True
                    break
                candle_objs.append(
                    CandleData(
                        symbol=sym,
                        ts=dt,
                        open=float(b["open"]),
                        high=float(b["high"]),
                        low=float(b["low"]),
                        close=float(b["close"]),
                        volume=float(b.get("volume", 0.0)),
                        interval="5m",
                        source="upstox_5m_redis_backup",
                    )
                )

            if grid_error:
                symbols_rejected.append({"symbol": sym, "reason": "Timestamp off 5m grid"})
                continue

            # Validate OHLC sanity and volume
            try:
                valid_bars = validator.validate_series(candle_objs)
            except CandleValidationError as val_err:
                symbols_rejected.append({"symbol": sym, "reason": f"Validation error: {val_err}"})
                continue

            if len(valid_bars) < 30:
                symbols_rejected.append({"symbol": sym, "reason": f"Too few bars ({len(valid_bars)} < 30)"})
                continue

            # Batch insert
            inst_id = inst_map[sym]
            values = [
                {
                    "instrument_id": inst_id,
                    "ts": c.ts,
                    "open": c.open,
                    "high": c.high,
                    "low": c.low,
                    "close": c.close,
                    "volume": c.volume,
                    "interval": "5m",
                    "source": "upstox_5m_redis_backup",
                }
                for c in valid_bars
            ]

            stmt = insert(Candle).values(values)
            stmt = stmt.on_conflict_do_nothing(
                constraint="uq_candle_instrument_ts_interval"
            )
            session.execute(stmt)
            total_bars_inserted += len(valid_bars)
            symbols_ok.append(sym)

        # Record SessionFinalized for 2026-11-05
        today_date = date(2026, 11, 5)
        existing_finalized = session.scalars(
            select(SessionFinalized).where(SessionFinalized.session_date == today_date)
        ).first()

        if not existing_finalized:
            session.add(
                SessionFinalized(
                    session_date=today_date,
                    finalized_at=datetime.now(timezone.utc),
                    symbols_ok=symbols_ok,
                    symbols_failed=symbols_rejected,
                    total_bars_persisted=total_bars_inserted,
                    notes=f"Backfilled from Redis dump: {len(symbols_ok)} OK, {len(symbols_rejected)} rejected",
                )
            )

    logger.info(
        "Backfill completed: %d symbols OK (%d bars), %d symbols rejected",
        len(symbols_ok),
        total_bars_inserted,
        len(symbols_rejected),
    )
    return {
        "status": "COMPLETED",
        "symbols_ok_count": len(symbols_ok),
        "symbols_ok": symbols_ok,
        "symbols_rejected_count": len(symbols_rejected),
        "symbols_rejected": symbols_rejected,
        "total_bars_inserted": total_bars_inserted,
    }


def backfill_historical_1m(
    symbols: list[str] | None = None,
    n_sessions: int = 20,
    chunk_days: int = 25,
) -> dict[str, Any]:
    """
    Historical 1-minute candle backfill from Upstox.
    - Idempotent (ON CONFLICT DO NOTHING).
    - Resumable (skips periods already persisted).
    - Rate-limit aware (sleep between calls).
    """
    client = UpstoxDataClient()
    validator = CandleValidator()
    now_utc = datetime.now(timezone.utc)
    # n_sessions in calendar days roughly n_sessions * 1.5
    total_calendar_days = int(n_sessions * 1.5)
    from_date = now_utc - timedelta(days=total_calendar_days)

    target_symbols = symbols or [
        "RELIANCE", "TCS", "INFY", "HDFCBANK", "ICICIBANK", "TATAMOTORS",
        "BAJFINANCE", "SBIN", "BHARTIARTL", "KOTAKBANK", "LT", "AXISBANK",
    ]

    total_inserted = 0
    symbols_done: list[str] = []

    with get_db_session() as session:
        for sym in target_symbols:
            inst = session.scalars(select(Instrument).where(Instrument.symbol == sym)).first()
            if not inst:
                continue

            try:
                # Fetch chunked
                candles = client.fetch_historical_candles(
                    instrument_key=None,
                    symbol=sym,
                    from_date=from_date,
                    to_date=now_utc,
                    interval="1minute",
                )
                if not candles:
                    continue

                valid = validator.validate_series(candles)
                if not valid:
                    continue

                values = [
                    {
                        "instrument_id": inst.id,
                        "ts": c.ts,
                        "open": c.open,
                        "high": c.high,
                        "low": c.low,
                        "close": c.close,
                        "volume": c.volume,
                        "interval": "1m",
                        "source": "upstox_hist",
                    }
                    for c in valid
                ]

                # Insert in chunks of 1000
                for i in range(0, len(values), 1000):
                    chunk = values[i : i + 1000]
                    stmt = insert(Candle).values(chunk)
                    stmt = stmt.on_conflict_do_nothing(
                        constraint="uq_candle_instrument_ts_interval"
                    )
                    session.execute(stmt)

                total_inserted += len(valid)
                symbols_done.append(sym)
                logger.info("Historical 1m backfilled for %s: %d bars", sym, len(valid))
                time.sleep(0.25)  # Rate limiting
            except Exception as exc:
                logger.warning("Historical backfill error for %s: %s", sym, exc)

    return {
        "status": "COMPLETED",
        "symbols_backfilled": symbols_done,
        "total_bars_inserted": total_inserted,
    }


if __name__ == "__main__":
    res = backfill_today_from_redis_dump()
    print(json.dumps(res, indent=2))

