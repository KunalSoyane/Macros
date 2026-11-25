"""
scripts/run_phase4g_tier1_feegate.py — Phase 4g Tier 1 Item 7:
From stored 2026-11-25 candles in macros_test, compute how many of 54 symbols pass
check_fee_viability(MAX_COST_R=0.25) at 10:00, 12:00, 13:15 IST for
equity = 10k, 15k, 20k, 25k, 30k, 50k.
"""
from __future__ import annotations

import os
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.data.audit_guard import enforce_test_environment

TEST_DB_URL = "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test"
_redis_pw = os.environ.get("REDIS_PASSWORD", "")
TEST_REDIS_URL = f"redis://:{_redis_pw}@redis:6379/1"

os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ["REDIS_DB"] = "1"
os.environ["MACROS_ENV"] = "paper"

enforce_test_environment(custom_db_url=TEST_DB_URL, custom_redis_url=TEST_REDIS_URL)

from sqlalchemy import text
from core.data.db import get_db_session
from core.data.validator import CandleData
from core.data.resampler import resample_1m_to_timeframe
from core.analysis.indicators import compute_snapshot
from core.analysis.screener import check_fee_viability

IST = timezone(timedelta(hours=5, minutes=30))


def load_candles_with_warmup(target_date: str) -> dict[str, list[CandleData]]:
    """Load 1m candles for target_date plus prior 5 days for 5m EMA-50 warmup."""
    start_dt = (datetime.strptime(target_date, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
    sql = text("""
        SELECT i.symbol, c.ts, c.open, c.high, c.low, c.close, c.volume
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m'
          AND DATE(c.ts AT TIME ZONE 'Asia/Kolkata') >= :start_dt
          AND DATE(c.ts AT TIME ZONE 'Asia/Kolkata') <= :target_date
          AND i.is_active = true
          AND i.segment = 'EQUITY'
        ORDER BY i.symbol, c.ts ASC
    """)
    by_sym: dict[str, list[CandleData]] = defaultdict(list)
    with get_db_session() as session:
        rows = session.execute(sql, {"start_dt": start_dt, "target_date": target_date}).fetchall()
    for sym, ts, o, h, l, c, v in rows:
        by_sym[sym].append(
            CandleData(symbol=sym, ts=ts, open=float(o), high=float(h), low=float(l), close=float(c), volume=float(v), interval="1m")
        )
    return dict(by_sym)


def main() -> None:
    by_sym = load_candles_with_warmup("2026-11-25")
    print(f"Loaded {len(by_sym)} symbols from macros_test (with warmup)")

    times = ["10:00", "12:00", "13:15"]
    equities = [10_000, 15_000, 20_000, 25_000, 30_000, 50_000]

    snapshots_by_time: dict[str, list[tuple[str, float, float]]] = {}
    for t_str in times:
        cutoff = datetime.strptime(f"2026-11-25 {t_str}:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
        snaps = []
        for sym, c_list in sorted(by_sym.items()):
            c_slice = [c for c in c_list if c.ts <= cutoff]
            bars = resample_1m_to_timeframe(c_slice, timeframe="5m", exclude_in_progress=True)
            if len(bars) < 51:
                continue
            snap = compute_snapshot(
                sym,
                highs=[b.high for b in bars],
                lows=[b.low for b in bars],
                closes=[b.close for b in bars],
                volumes=[b.volume for b in bars],
                opens=[b.open for b in bars],
            )
            snaps.append((sym, snap.last_close, snap.atr_14))
        snapshots_by_time[t_str] = snaps
        print(f"Snapshot count at {t_str} IST: {len(snaps)}/54")

    print("\nEquity | 10:00 IST (pass/54) | 12:00 IST (pass/54) | 13:15 IST (pass/54) | Passing Symbols (13:15)")
    print("-" * 105)
    for eq in equities:
        row_parts = [f"{eq:>6}"]
        syms_1315 = []
        for t_str in times:
            passed = []
            for sym, price, atr in snapshots_by_time[t_str]:
                res = check_fee_viability(price=price, atr=atr, equity=float(eq), max_cost_r=0.25, product="equity_intraday")
                if res.viable:
                    passed.append(sym)
            row_parts.append(f"{len(passed):>2}/{len(snapshots_by_time[t_str])}".ljust(19))
            if t_str == "13:15":
                syms_1315 = passed
        print(" | ".join(row_parts) + " | " + (", ".join(syms_1315[:8]) + ("..." if len(syms_1315) > 8 else "")))


if __name__ == "__main__":
    main()
