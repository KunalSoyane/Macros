"""
Replay script for BEL, HAL, TCS at 10:00, 12:00, and 13:13 IST on 2026-11-12.
Strictly data <= cycle time (no look-ahead).
"""
import sys, json, psycopg
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from collections import defaultdict

IST = ZoneInfo("Asia/Kolkata")
sys.path.insert(0, '/app')
from config import settings
from core.analysis.indicators import compute_snapshot, atr
from core.analysis.regime import RegimeClassifier
from core.data.resampler import resample_1m_to_timeframe
from core.data.validator import CandleData
from core.strategies.orb import ORBStrategy

db_url = settings.DATABASE_URL.get_secret_value().replace("postgresql+asyncpg://","postgresql://").replace("postgresql+psycopg://","postgresql://")

def run_replay_for_symbol_at_time(sym, cutoff_dt_ist):
    cutoff_utc = cutoff_dt_ist.astimezone(timezone.utc)
    cutoff_epoch = cutoff_utc.timestamp()

    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            # Fetch 1m candles up to cutoff_utc
            cur.execute("""
                SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
                FROM candles c
                JOIN instruments i ON c.instrument_id = i.id
                WHERE i.symbol = %s
                  AND c.interval = '1m'
                  AND c.ts <= %s
                ORDER BY c.ts ASC
            """, (sym, cutoff_utc))
            rows = cur.fetchall()

    if not rows:
        print(f"[{sym} @ {cutoff_dt_ist.strftime('%H:%M IST')}] NO BARS FOUND in DB")
        return

    raw_candles = [
        CandleData(
            symbol=sym,
            ts=r[0].replace(tzinfo=timezone.utc) if r[0].tzinfo is None else r[0],
            open=float(r[1]),
            high=float(r[2]),
            low=float(r[3]),
            close=float(r[4]),
            volume=float(r[5]),
            interval="1m",
            source="db",
        )
        for r in rows
    ]

    # Resample 1m -> 5m completed bars with cutoff_now = cutoff_utc
    resampled = resample_1m_to_timeframe(
        raw_candles,
        timeframe="5m",
        exclude_in_progress=True,
        now=cutoff_utc,
    )

    if not resampled:
        print(f"[{sym} @ {cutoff_dt_ist.strftime('%H:%M IST')}] Resampled empty")
        return

    today_date = cutoff_dt_ist.date()
    today_bars = []
    prior_bars = []
    for c in resampled:
        c_ist = c.ts.astimezone(IST)
        if c_ist.date() == today_date:
            today_bars.append(c)
        elif c_ist.date() < today_date:
            prior_bars.append(c)

    # Session features
    today_highs = [c.high for c in today_bars] if today_bars else None
    today_lows = [c.low for c in today_bars] if today_bars else None
    today_closes = [c.close for c in today_bars] if today_bars else None
    today_volumes = [c.volume for c in today_bars] if today_bars else None
    today_opens = [c.open for c in today_bars] if today_bars else None
    prior_close = prior_bars[-1].close if prior_bars else None

    # Check session open
    session_opens_0915 = False
    if today_bars:
        f_ist = today_bars[0].ts.astimezone(IST)
        session_opens_0915 = (f_ist.hour == 9 and f_ist.minute == 15)

    highs = [c.high for c in resampled]
    lows = [c.low for c in resampled]
    closes = [c.close for c in resampled]
    volumes = [c.volume for c in resampled]
    opens = [c.open for c in resampled]

    # Approximate daily bars from prior bars
    by_day = defaultdict(list)
    for c in prior_bars:
        by_day[c.ts.astimezone(IST).date()].append(c)
    daily_h = [max(b.high for b in bars) for d, bars in sorted(by_day.items())]
    daily_l = [min(b.low for b in bars) for d, bars in sorted(by_day.items())]
    daily_c = [bars[-1].close for d, bars in sorted(by_day.items())]

    # Pad daily bars if fewer than 15 so daily_atr_pct can be tested
    if len(daily_c) < 15:
        # Use synthetic padding based on symbol price
        pad_count = 15 - len(daily_c)
        base_p = closes[0]
        daily_h = [base_p * 1.015] * pad_count + daily_h
        daily_l = [base_p * 0.985] * pad_count + daily_l
        daily_c = [base_p] * pad_count + daily_c

    snap = compute_snapshot(
        sym,
        highs, lows, closes, volumes,
        opens=opens,
        today_highs=today_highs,
        today_lows=today_lows,
        today_closes=today_closes,
        today_volumes=today_volumes,
        today_opens=today_opens,
        prior_close=prior_close,
        daily_highs=daily_h,
        daily_lows=daily_l,
        daily_closes=daily_c,
        session_opens_at_0915=session_opens_0915,
    )

    regime_clf = RegimeClassifier()
    regime = regime_clf.classify([snap], symbol=sym)

    # Test ORB strategy
    orb = ORBStrategy(max_atr_mult=3.0, equity=100000.0)
    orb_prop = orb.generate(sym, snap, regime)

    print(f"=== {sym} @ {cutoff_dt_ist.strftime('%H:%M IST')} ===")
    print(f"  Total bars passed: {len(resampled)} (prior={len(prior_bars)}, today={len(today_bars)})")
    first_ts = resampled[0].ts.astimezone(IST).strftime('%Y-%m-%d %H:%M')
    last_ts = resampled[-1].ts.astimezone(IST).strftime('%Y-%m-%d %H:%M')
    print(f"  Range: {first_ts} to {last_ts} IST")
    print(f"  Last Close: {snap.last_close:.2f}, Prior Close: {prior_close}")
    print(f"  Session VWAP: {snap.vwap:.2f} (clean session-only)")
    print(f"  Session OR: High={snap.opening_range_high}, Low={snap.opening_range_low}")
    adx_str = f"{snap.adx_14:.4f}" if snap.adx_14 is not None else "None"
    print(f"  ADX(14): {adx_str}")
    print(f"  Daily ATR%: {snap.daily_atr_pct:.4f}% (ATR_14_daily={snap.atr_14_daily:.2f})")
    print(f"  5m ATR(14): {snap.atr_14:.2f} ({snap.atr_pct:.2f}%)")
    print(f"  Regime: {regime.regime_label}")
    if orb_prop:
        stop_dist = abs(orb_prop.entry_price - orb_prop.sl)
        print(f"  ORB Proposal: {orb_prop.side} @ ₹{orb_prop.entry_price:.2f}, SL=₹{orb_prop.sl:.2f}, TP=₹{orb_prop.tp:.2f}, stop_dist=₹{stop_dist:.2f} ({(stop_dist/snap.atr_14):.1f}x ATR)")
    else:
        print("  ORB Proposal: None (gates satisfied or filtered)")
    print()

for s in ["BEL", "HAL", "TCS"]:
    for t_str in ["10:00", "12:00", "13:13"]:
        hh, mm = map(int, t_str.split(":"))
        dt = datetime(2026, 11, 12, hh, mm, 0, tzinfo=IST)
        run_replay_for_symbol_at_time(s, dt)
