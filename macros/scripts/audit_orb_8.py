import sys
from datetime import datetime, timezone, date
from zoneinfo import ZoneInfo
import numpy as np
import psycopg

sys.path.insert(0, '/app')

from config import settings
from core.engine import TradingEngine
from core.data.resampler import resample_1m_to_timeframe
from core.data.validator import CandleData
from core.analysis.indicators import atr
from exec.fees import evaluate_cost_gate

IST = ZoneInfo("Asia/Kolkata")
db_url = (settings.DATABASE_URL.get_secret_value()
          .replace("postgresql+asyncpg://", "postgresql://")
          .replace("postgresql+psycopg://", "postgresql://"))

with psycopg.connect(db_url) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT i.symbol FROM instruments i JOIN candles c ON c.instrument_id = i.id WHERE c.interval = '1m'")
        all_syms = [r[0] for r in cur.fetchall()]

events = []

for sym in all_syms:
    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
                FROM candles c JOIN instruments i ON c.instrument_id = i.id
                WHERE i.symbol = %s AND c.interval = '1m' ORDER BY c.ts ASC
            """, (sym,))
            raw_s = [CandleData(symbol=sym, ts=r[0].replace(tzinfo=timezone.utc) if r[0].tzinfo is None else r[0],
                                open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]), volume=float(r[5]))
                     for r in cur.fetchall()]
    if not raw_s:
        continue

    # Filter out special short sessions (Muhurat)
    filt_1m = TradingEngine._filter_valid_warmup_candles(raw_s, date(2026, 11, 12))
    r_5m = resample_1m_to_timeframe(filt_1m, timeframe="5m", exclude_in_progress=False)

    # Group 5m bars by IST date
    by_date = {}
    for c in r_5m:
        d = c.ts.astimezone(IST).date()
        by_date.setdefault(d, []).append(c)

    for d, day_bars in by_date.items():
        if len(day_bars) < 4:
            continue
        first_bar_ist = day_bars[0].ts.astimezone(IST)
        if first_bar_ist.hour != 9 or first_bar_ist.minute != 15:
            continue

        or_h = max(c.high for c in day_bars[:3])
        or_l = min(c.low for c in day_bars[:3])

        # Walk through subsequent bars until first breakout
        breakout_done = False
        for idx in range(3, len(day_bars)):
            if breakout_done:
                break
            c = day_bars[idx]
            # Need ATR(14) up to this bar across all bars up to idx
            # Find index in r_5m
            bar_idx_in_all = r_5m.index(c)
            if bar_idx_in_all < 14:
                continue
            hist_bars = r_5m[:bar_idx_in_all + 1]
            h_arr = [b.high for b in hist_bars]
            l_arr = [b.low for b in hist_bars]
            c_arr = [b.close for b in hist_bars]
            atr_5m = atr(h_arr, l_arr, c_arr, period=14)
            if atr_5m <= 0:
                continue

            entry = c.close
            if entry > or_h:
                side = "BUY"
                breakout_done = True
                events.append({
                    "symbol": sym, "date": str(d), "side": side, "entry": entry,
                    "or_h": or_h, "or_l": or_l, "atr_5m": atr_5m
                })
            elif entry < or_l:
                side = "SELL"
                breakout_done = True
                events.append({
                    "symbol": sym, "date": str(d), "side": side, "entry": entry,
                    "or_h": or_h, "or_l": or_l, "atr_5m": atr_5m
                })

print(f"Total unique breakout events found: {len(events)}")

designs = ["opposite_range", "atr_k_1.5", "atr_k_2.0", "atr_k_3.0"]

for design in designs:
    mults = []
    pcts = []
    passed_cost = 0

    for ev in events:
        entry = ev["entry"]
        side = ev["side"]
        atr_5m = ev["atr_5m"]

        if design == "opposite_range":
            if side == "BUY":
                sl = ev["or_l"]
                stop_dist = entry - sl
                tp = entry + 2.0 * stop_dist
            else:
                sl = ev["or_h"]
                stop_dist = sl - entry
                tp = entry - 2.0 * stop_dist
        elif design == "atr_k_1.5":
            stop_dist = 1.5 * atr_5m
            sl = entry - stop_dist if side == "BUY" else entry + stop_dist
            tp = entry + 2.0 * stop_dist if side == "BUY" else entry - 2.0 * stop_dist
        elif design == "atr_k_2.0":
            stop_dist = 2.0 * atr_5m
            sl = entry - stop_dist if side == "BUY" else entry + stop_dist
            tp = entry + 2.0 * stop_dist if side == "BUY" else entry - 2.0 * stop_dist
        elif design == "atr_k_3.0":
            stop_dist = 3.0 * atr_5m
            sl = entry - stop_dist if side == "BUY" else entry + stop_dist
            tp = entry + 2.0 * stop_dist if side == "BUY" else entry - 2.0 * stop_dist

        if stop_dist <= 0:
            continue

        mult = stop_dist / atr_5m
        pct = (stop_dist / entry) * 100.0
        mults.append(mult)
        pcts.append(pct)

        # Cost gate check
        gate = evaluate_cost_gate(entry, sl, tp, product_profile="equity_intraday")
        if gate.passed:
            passed_cost += 1

    print(f"\n=== DESIGN: {design} ===")
    print(f"Evaluated events: {len(mults)}")
    print(f"Stop distance in 5m-ATR multiples:")
    print(f"  Min:    {np.min(mults):.2f}")
    print(f"  25%:    {np.percentile(mults, 25):.2f}")
    print(f"  Median: {np.median(mults):.2f}")
    print(f"  75%:    {np.percentile(mults, 75):.2f}")
    print(f"  Max:    {np.max(mults):.2f}")
    print(f"Stop distance as % of price:")
    print(f"  Min:    {np.min(pcts):.2f}%")
    print(f"  25%:    {np.percentile(pcts, 25):.2f}%")
    print(f"  Median: {np.median(pcts):.2f}%")
    print(f"  75%:    {np.percentile(pcts, 75):.2f}%")
    print(f"  Max:    {np.max(pcts):.2f}%")
    print(f"Cost gate pass: {passed_cost} / {len(mults)} ({passed_cost / len(mults) * 100:.1f}%)")

