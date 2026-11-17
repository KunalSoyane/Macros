import os
from datetime import datetime, timezone, timedelta
import psycopg
from config import settings
from core.data.validator import CandleData
from core.data.resampler import resample_1m_to_timeframe
from core.engine import TradingEngine
from core.analysis.indicators import compute_snapshot

IST = timezone(timedelta(hours=5, minutes=30))
raw_db = settings.DATABASE_URL.get_secret_value() if hasattr(settings.DATABASE_URL, "get_secret_value") else str(settings.DATABASE_URL)
db_url = raw_db.replace('+psycopg', '')

def run_test(sym, t_str):
    hour, minute = map(int, t_str.split(':'))
    cutoff_dt_ist = datetime(2026, 11, 13, hour, minute, tzinfo=IST)
    cutoff_utc = cutoff_dt_ist.astimezone(timezone.utc)
    trade_date = cutoff_dt_ist.date()

    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
                FROM candles c JOIN instruments i ON c.instrument_id = i.id
                WHERE i.symbol = %s AND c.interval = '1m' AND c.ts <= %s
                ORDER BY c.ts ASC
            """, (sym, cutoff_utc))
            rows = cur.fetchall()

    raw_candles = [
        CandleData(
            symbol=sym,
            ts=r[0].replace(tzinfo=timezone.utc) if r[0].tzinfo is None else r[0],
            open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]), volume=float(r[5])
        )
        for r in rows
    ]

    valid_candles = TradingEngine._filter_valid_warmup_candles(raw_candles, trade_date)
    resampled = resample_1m_to_timeframe(valid_candles, timeframe="5m", exclude_in_progress=True, now=cutoff_utc)

    # Run 1 & Run 2
    runs = []
    for r_idx in (1, 2):
        highs = [c.high for c in resampled]
        lows = [c.low for c in resampled]
        closes = [c.close for c in resampled]
        volumes = [c.volume for c in resampled]
        opens = [c.open for c in resampled]

        today_bars = [c for c in resampled if c.ts.astimezone(IST).date() == trade_date]
        today_highs = [c.high for c in today_bars] if today_bars else None
        today_lows = [c.low for c in today_bars] if today_bars else None
        today_closes = [c.close for c in today_bars] if today_bars else None
        today_volumes = [c.volume for c in today_bars] if today_bars else None
        today_opens = [c.open for c in today_bars] if today_bars else None

        prior_bars = [c for c in resampled if c.ts.astimezone(IST).date() < trade_date]
        prior_close = prior_bars[-1].close if prior_bars else None
        session_opens_at_0915 = today_bars[0].ts.astimezone(IST).strftime('%H:%M') == '09:15' if today_bars else False

        snap = compute_snapshot(
            symbol=sym,
            highs=highs,
            lows=lows,
            closes=closes,
            volumes=volumes,
            opens=opens,
            today_highs=today_highs,
            today_lows=today_lows,
            today_closes=today_closes,
            today_volumes=today_volumes,
            today_opens=today_opens,
            prior_close=prior_close,
            session_opens_at_0915=session_opens_at_0915,
        )
        last3 = [(c.ts.astimezone(IST).strftime('%Y-%m-%d %H:%M'), c.close) for c in resampled[-3:]]
        runs.append((snap, last3))

    snap1, last3_1 = runs[0]
    snap2, last3_2 = runs[1]
    identical = (snap1 == snap2 and last3_1 == last3_2)
    print(f"=== {sym} @ {t_str} IST ===")
    print(f"Run 1 Last 3 bars: {last3_1}")
    print(f"Run 2 Last 3 bars: {last3_2}")
    print(f"Run 1 Snapshot: close={snap1.last_close:.2f} ema9={snap1.ema_9:.2f} vwap={snap1.vwap:.2f} rsi={snap1.rsi_14:.2f} adx={snap1.adx_14}")
    print(f"Run 2 Snapshot: close={snap2.last_close:.2f} ema9={snap2.ema_9:.2f} vwap={snap2.vwap:.2f} rsi={snap2.rsi_14:.2f} adx={snap2.adx_14}")
    print(f"Identical across runs: {identical}\n")

if __name__ == "__main__":
    for sym in ["BEL", "TCS"]:
        for t_str in ["12:00", "13:13"]:
            run_test(sym, t_str)
