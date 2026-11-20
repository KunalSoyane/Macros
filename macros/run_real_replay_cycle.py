import os
import sys
import time
import logging
from datetime import datetime, timezone
from sqlalchemy import text

# Configure environment
os.environ["MACROS_ENV"] = "paper"
sys.path.insert(0, "macros")

from config import settings
from core.data.db import get_db_session
from core.data.validator import CandleData
from core.engine import TradingEngine
from core.data.client_upstox import UpstoxDataClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("replay_runner")

def load_stored_candles_from_postgres():
    logger.info("Loading stored real 1m candles from PostgreSQL...")
    sql = text("""
        SELECT i.symbol, c.ts, c.open, c.high, c.low, c.close, c.volume, c.interval, c.source
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m' AND c.source = 'upstox_live'
        ORDER BY c.ts ASC
    """)
    candles_by_sym = {}
    with get_db_session() as session:
        rows = session.execute(sql).fetchall()
        for r in rows:
            sym = r[0]
            if sym not in candles_by_sym:
                candles_by_sym[sym] = []
            candles_by_sym[sym].append(
                CandleData(
                    symbol=sym,
                    ts=r[1],
                    open=float(r[2]),
                    high=float(r[3]),
                    low=float(r[4]),
                    close=float(r[5]),
                    volume=float(r[6]),
                    interval=r[7],
                    source=r[8],
                )
            )
    logger.info(f"Loaded stored candles for {len(candles_by_sym)} symbols from PostgreSQL.")
    return candles_by_sym

def main():
    candles_by_sym = load_stored_candles_from_postgres()

    engine = TradingEngine()

    # Clear freeze keys in Redis for paper replay
    if engine.r:
        engine.r.delete("macros:freeze:data_feed")
        engine.r.delete("macros:freeze:ip_mismatch")
        engine.r.delete("macros:health:core:consecutive_failures")

    # Patch fetch_intraday_candles to return stored real candles
    def mock_fetch(self, instrument_key=None, symbol=""):
        return candles_by_sym.get(symbol, [])

    UpstoxDataClient.fetch_intraday_candles = mock_fetch
    object.__setattr__(settings, "ENTRY_CUTOFF_IST", "23:59")
    TradingEngine._is_market_open = lambda self: True

    print("=" * 80)
    print("STARTING REAL STORED CANDLE REPLAY THROUGH RUN_CYCLE")
    print(f"Candle Source: PostgreSQL 'candles' table (source='upstox_live', interval='1m')")
    print(f"Execution Mode: {settings.MACROS_ENV.upper()}")
    print("=" * 80)

    start_t = time.time()
    result = engine.run_cycle()
    duration = time.time() - start_t

    print("=" * 80)
    print(f"REPLAY COMPLETE: status={result.get('status')} duration={duration:.2f}s")
    print("=" * 80)

if __name__ == "__main__":
    main()
