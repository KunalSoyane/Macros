"""
scripts/backfill_phase4i_history.py — Backfill historical 1m candles into macros_test.

Phase 4i Item 9:
- Backfill at least 120 sessions of 1-minute historical candles from Upstox API
  into the TEST DB only (macros_test).
- 54 active equity symbols.
- 30-day chunks from 2026-05-01 to 2026-11-26 (7 chunks per symbol).
- Respects rate limits (0.12s delay between calls).
- Reports:
  - Bars per symbol per date summary
  - Date gaps (weekends, holidays)
  - Special / Muhurat sessions (< 300 bars) and how they are excluded
  - Total valid sessions (target >= 120 sessions)
"""
from __future__ import annotations

import datetime
import os
import sys
import time
from collections import defaultdict
from typing import Any

import httpx
from sqlalchemy import create_engine, text

# Force test DB
TEST_DB_URL = os.environ.get(
    "DATABASE_URL",
    "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test",
)
UPSTOX_V2_BASE = "https://api.upstox.com/v2/historical-candle"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def get_equity_instruments(engine) -> dict[str, tuple[int, str]]:
    """Returns mapping: symbol -> (instrument_id, isin_key)."""
    from core.data.instruments import resolve_instrument_key
    from core.engine import DEFAULT_ACTIVE_INSTRUMENTS

    equity_syms = [i["symbol"] for i in DEFAULT_ACTIVE_INSTRUMENTS if i.get("segment") == "EQUITY"]

    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT symbol, id FROM instruments WHERE segment='EQUITY';")
        ).fetchall()
        id_map = {r[0]: r[1] for r in rows}

    result = {}
    for sym in equity_syms:
        if sym in id_map:
            key = resolve_instrument_key(sym)
            result[sym] = (id_map[sym], key)
    return result


def generate_30d_chunks(start_d: datetime.date, end_d: datetime.date) -> list[tuple[datetime.date, datetime.date]]:
    cur_to = end_d
    chunks = []
    while cur_to > start_d:
        cur_from = max(start_d, cur_to - datetime.timedelta(days=30))
        chunks.append((cur_from, cur_to))
        cur_to = cur_from
    return chunks


def fetch_and_insert_chunk(
    client: httpx.Client,
    engine,
    symbol: str,
    inst_id: int,
    inst_key: str,
    from_d: datetime.date,
    to_d: datetime.date,
) -> int:
    url = f"{UPSTOX_V2_BASE}/{inst_key}/1minute/{to_d.strftime('%Y-%m-%d')}/{from_d.strftime('%Y-%m-%d')}"
    resp = client.get(url, headers={"Accept": "application/json"}, timeout=15.0)
    if resp.status_code != 200:
        return 0
    data = resp.json().get("data", {}).get("candles", [])
    if not data:
        return 0

    rows = []
    for r in data:
        ts = datetime.datetime.fromisoformat(r[0])
        rows.append({
            "iid": inst_id,
            "ts": ts,
            "o": float(r[1]),
            "h": float(r[2]),
            "l": float(r[3]),
            "c": float(r[4]),
            "v": float(r[5]),
            "interval": "1m",
            "source": "upstox_hist",
        })

    with engine.begin() as conn:
        conn.execute(
            text("""
                INSERT INTO candles (instrument_id, ts, open, high, low, close, volume, interval, source)
                VALUES (:iid, :ts, :o, :h, :l, :c, :v, :interval, :source)
                ON CONFLICT (instrument_id, ts, interval) DO NOTHING;
            """),
            rows,
        )
    return len(rows)


def run_backfill() -> None:
    print(f"Connecting to test database: {TEST_DB_URL}")
    engine = create_engine(TEST_DB_URL)

    sym_info = get_equity_instruments(engine)
    print(f"Found {len(sym_info)} equity symbols to backfill.")

    start_date = datetime.date(2026, 5, 1)
    end_date = datetime.date(2026, 11, 26)
    chunks = generate_30d_chunks(start_date, end_date)
    print(f"Target range: {start_date} to {end_date} in {len(chunks)} 30-day chunks.")

    total_inserted = 0
    t0 = time.time()
    with httpx.Client(timeout=20.0) as client:
        for idx, (sym, (inst_id, inst_key)) in enumerate(sym_info.items(), 1):
            sym_bars = 0
            for from_d, to_d in chunks:
                bars = fetch_and_insert_chunk(client, engine, sym, inst_id, inst_key, from_d, to_d)
                sym_bars += bars
                total_inserted += bars
                time.sleep(0.12)  # rate limit compliance
            print(f"[{idx:2d}/{len(sym_info)}] {sym:12s} ({inst_key}): {sym_bars:6d} bars backfilled")

    elapsed = time.time() - t0
    print(f"\nBackfill phase complete: {total_inserted} total candles inserted in {elapsed:.1f}s.")

    # Audit sessions from DB
    audit_sessions(engine)


def audit_sessions(engine) -> None:
    print("\n" + "=" * 70)
    print("SESSION AUDIT REPORT (Item 9)")
    print("=" * 70)

    with engine.connect() as conn:
        # Get count of bars per date across all symbols
        sql = text("""
            SELECT
                DATE(c.ts AT TIME ZONE 'Asia/Kolkata') AS session_date,
                COUNT(DISTINCT i.symbol) AS sym_count,
                COUNT(*) AS total_bars,
                MIN(c.ts AT TIME ZONE 'Asia/Kolkata')::time AS min_time,
                MAX(c.ts AT TIME ZONE 'Asia/Kolkata')::time AS max_time,
                ROUND(COUNT(*)::numeric / NULLIF(COUNT(DISTINCT i.symbol), 0), 1) AS avg_bars_per_sym
            FROM candles c
            JOIN instruments i ON c.instrument_id = i.id
            WHERE c.interval = '1m'
              AND i.segment = 'EQUITY'
              AND i.symbol NOT LIKE 'IDEM%' AND i.symbol NOT LIKE 'SRC%' AND i.symbol NOT LIKE 'SW%' AND i.symbol NOT LIKE 'TZ%'
            GROUP BY DATE(c.ts AT TIME ZONE 'Asia/Kolkata')
            ORDER BY session_date ASC;
        """)
        rows = conn.execute(sql).fetchall()

    standard_sessions = []
    special_sessions = []
    all_dates = []

    for r in rows:
        d = r[0]
        sym_cnt = r[1]
        tot_bars = r[2]
        min_t = str(r[3])
        max_t = str(r[4])
        avg_bars = float(r[5])
        all_dates.append(d)

        # Standard full trading session: 09:15 to 15:29 = 375 bars per symbol (>= 350 bars to allow slight tick drop)
        if avg_bars >= 350 and min_t.startswith("09:15"):
            standard_sessions.append((d, sym_cnt, tot_bars, min_t, max_t, avg_bars))
        else:
            special_sessions.append((d, sym_cnt, tot_bars, min_t, max_t, avg_bars))

    print(f"Total dates in database: {len(rows)}")
    print(f"Full-day standard sessions (>=350 bars/sym, 09:15 open): {len(standard_sessions)} (Target >= 120)")
    print(f"Special / Muhurat / Short sessions (<350 bars or non-09:15 open): {len(special_sessions)}")

    print("\n--- Special / Muhurat Sessions Detected & Excluded ---")
    if special_sessions:
        for s in special_sessions:
            print(f"  Date: {s[0]} | Symbols: {s[1]:2d} | Total bars: {s[2]:5d} | Hours: {s[3]} - {s[4]} | Avg bars/sym: {s[5]} [EXCLUDED]")
    else:
        print("  None detected.")

    # Date gaps analysis (non-trading days: weekends and exchange holidays)
    print("\n--- Date Gaps (Weekends & NSE Holidays) ---")
    if all_dates:
        cur = all_dates[0]
        end = all_dates[-1]
        gaps = []
        while cur <= end:
            if cur not in all_dates:
                weekday = cur.strftime("%a")
                gaps.append((cur, weekday))
            cur += datetime.timedelta(days=1)

        weekend_gaps = [g for g in gaps if g[1] in ("Sat", "Sun")]
        holiday_gaps = [g for g in gaps if g[1] not in ("Sat", "Sun")]
        print(f"  Weekend days correctly excluded: {len(weekend_gaps)}")
        print(f"  Exchange holidays detected ({len(holiday_gaps)}):")
        for h, wd in holiday_gaps:
            print(f"    {h} ({wd}) - NSE Holiday")

    # Sample bars per symbol for first 5 and last 5 standard dates
    print("\n--- Sample Bars per Date (First 5 and Last 5 Sessions) ---")
    sample_sessions = standard_sessions[:5] + standard_sessions[-5:]
    for s in sample_sessions:
        print(f"  {s[0]}: {s[1]} symbols, {s[2]} total bars, avg {s[5]} bars/symbol (hours {s[3]}..{s[4]})")


if __name__ == "__main__":
    run_backfill()
