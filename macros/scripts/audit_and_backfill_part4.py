"""
scripts/audit_and_backfill_part4.py — Phase 4i Part 4 Item 9:
Audit macros_test 1m candles across all sessions, query Upstox /v2/market/holidays,
identify holidays/short sessions and symbol gaps, and optionally backfill missing
regular-session symbol-dates into macros_test ONLY.
"""
from __future__ import annotations

import os
import sys
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test",
)
os.environ.setdefault("MACROS_ENV", "paper")
os.environ.setdefault("LIVE_TRADING_ARMED", "false")
os.environ.setdefault("LIVE_PHASE_L_CONFIRMED", "false")

from sqlalchemy import text
from core.data.audit_guard import enforce_test_environment
from core.data.db import get_db_session
from core.data.client_upstox import UpstoxDataClient
from core.engine import DEFAULT_ACTIVE_INSTRUMENTS

IST = timezone(timedelta(hours=5, minutes=30))
UNIVERSE_SYMBOLS = sorted({
    d["symbol"]
    for d in DEFAULT_ACTIVE_INSTRUMENTS
    if isinstance(d, dict) and "symbol" in d and str(d.get("segment", "EQUITY")).upper() == "EQUITY"
})


def main() -> None:
    enforce_test_environment()
    print(f"Universe symbols: {len(UNIVERSE_SYMBOLS)}")

    # 1. Fetch holidays from Upstox
    client = UpstoxDataClient()
    holidays = client.fetch_market_holidays()
    holiday_map: dict[str, str] = {}
    for h in holidays:
        d = str(h.get("date", ""))
        desc = str(h.get("description", ""))
        closed = h.get("closed_exchanges", []) or []
        if "NSE" in [str(x).upper() for x in closed]:
            holiday_map[d] = desc
    print(f"Upstox NSE holidays returned: {len(holiday_map)}")
    for d in sorted(holiday_map):
        if "2026-05-01" <= d <= "2026-12-05":
            print(f"  HOLIDAY: {d} -> {holiday_map[d]}")

    # 2. Audit macros_test candles per date & symbol
    sql = text("""
        SELECT
            DATE(c.ts AT TIME ZONE 'Asia/Kolkata') AS dt,
            i.symbol,
            COUNT(*) AS bar_count,
            MIN(TO_CHAR(c.ts AT TIME ZONE 'Asia/Kolkata', 'HH24:MI')) AS first_bar,
            MAX(TO_CHAR(c.ts AT TIME ZONE 'Asia/Kolkata', 'HH24:MI')) AS last_bar
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m'
          AND i.is_active = true
          AND i.segment = 'EQUITY'
        GROUP BY dt, i.symbol
        ORDER BY dt ASC, i.symbol ASC
    """)
    by_date: dict[str, dict[str, tuple[int, str, str]]] = defaultdict(dict)
    with get_db_session() as session:
        rows = session.execute(sql).fetchall()

    for dt, sym, cnt, first_b, last_b in rows:
        if sym in UNIVERSE_SYMBOLS:
            by_date[str(dt)][sym] = (int(cnt), str(first_b), str(last_b))

    all_dates = sorted(by_date.keys())
    print(f"Total distinct dates in macros_test: {len(all_dates)} ({all_dates[0]} to {all_dates[-1]})")

    clean_dates: list[str] = []
    short_or_special: list[tuple[str, int, int, int, str, str]] = []
    incomplete_dates: list[tuple[str, int, list[str], int, int]] = []

    for d_str in all_dates:
        sym_map = by_date[d_str]
        sym_cnt = len(sym_map)
        counts = [v[0] for v in sym_map.values()]
        firsts = sorted({v[1] for v in sym_map.values()})
        lasts = sorted({v[2] for v in sym_map.values()})
        min_bars, max_bars = min(counts), max(counts)
        missing = [s for s in UNIVERSE_SYMBOLS if s not in sym_map]

        if d_str in holiday_map or min_bars < 350 or firsts[0] != "09:15":
            short_or_special.append((d_str, sym_cnt, min_bars, max_bars, firsts[0], lasts[-1]))
        elif sym_cnt < len(UNIVERSE_SYMBOLS):
            incomplete_dates.append((d_str, sym_cnt, missing, min_bars, max_bars))
        else:
            clean_dates.append(d_str)

    print(f"\nSHORT / SPECIAL / HOLIDAY SESSIONS ({len(short_or_special)}):")
    for d_str, sym_cnt, min_b, max_b, f_b, l_b in short_or_special:
        reason = holiday_map.get(d_str, "short/non-09:15")
        print(f"  {d_str}: syms={sym_cnt}, bars={min_b}..{max_b}, window={f_b}..{l_b} ({reason})")

    print(f"\nINCOMPLETE REGULAR SESSIONS ({len(incomplete_dates)}):")
    for d_str, sym_cnt, missing, min_b, max_b in incomplete_dates:
        print(f"  {d_str}: syms={sym_cnt}/54, bars={min_b}..{max_b}, missing={missing[:10]}{'...' if len(missing) > 10 else ''}")

    print(f"\nCLEAN REGULAR SESSIONS: {len(clean_dates)} ({clean_dates[0]} to {clean_dates[-1]})")

    if "--backfill" in sys.argv and incomplete_dates:
        print("\nBackfilling incomplete symbol-dates into macros_test...")
        with get_db_session() as session:
            inst_rows = session.execute(
                text("SELECT id, symbol, upstox_instrument_key FROM instruments WHERE is_active = true AND segment = 'EQUITY'")
            ).fetchall()
            inst_map = {r[1]: (r[0], r[2]) for r in inst_rows}

            inserted_total = 0
            for d_str, _, missing, _, _ in incomplete_dates:
                d_obj = date.fromisoformat(d_str)
                from_dt = datetime(d_obj.year, d_obj.month, d_obj.day, 9, 0, tzinfo=IST)
                to_dt = datetime(d_obj.year, d_obj.month, d_obj.day, 15, 35, tzinfo=IST)
                for sym in missing:
                    if sym not in inst_map:
                        continue
                    inst_id, ikey = inst_map[sym]
                    candles = client.fetch_historical_candles(
                        symbol=sym,
                        instrument_key=ikey,
                        interval="1m",
                        from_date=from_dt,
                        to_date=to_dt,
                    )
                    for c in candles:
                        session.execute(
                            text("""
                                INSERT INTO candles (instrument_id, interval, ts, open, high, low, close, volume, source)
                                VALUES (:iid, '1m', :ts, :o, :h, :l, :c, :v, 'upstox_historical')
                                ON CONFLICT DO NOTHING
                            """),
                            {
                                "iid": inst_id,
                                "ts": c.ts,
                                "o": c.open,
                                "h": c.high,
                                "l": c.low,
                                "c": c.close,
                                "v": c.volume,
                            },
                        )
                        inserted_total += 1
                    time.sleep(0.15)
            session.commit()
            print(f"Backfill complete: inserted_attempted={inserted_total}")


if __name__ == "__main__":
    main()
