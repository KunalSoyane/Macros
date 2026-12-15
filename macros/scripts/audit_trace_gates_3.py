import sys
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import linecache
import psycopg

sys.path.insert(0, '/app')

from config import settings
from core.analysis.indicators import compute_snapshot, TechnicalSnapshot
from core.analysis.regime import RegimeClassifier
from core.data.resampler import resample_1m_to_timeframe
from core.data.validator import CandleData
from core.strategies.orb import ORBStrategy
from core.strategies.vwap_pullback import VWAPPullbackStrategy
from core.strategies.momentum import MomentumStrategy
from core.strategies.donchian_breakout import DonchianBreakoutStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.breakout import BreakoutStrategy

IST = ZoneInfo("Asia/Kolkata")
db_url = (settings.DATABASE_URL.get_secret_value()
          .replace("postgresql+asyncpg://", "postgresql://")
          .replace("postgresql+psycopg://", "postgresql://"))

SYMBOLS = ["BEL", "HAL", "TCS"]
TIMES   = ["10:00", "12:00", "13:13"]

def trace_return_none(func, *args, **kwargs):
    last_return_line = None
    target_code = func.__code__
    def tracer(frame, event, arg):
        nonlocal last_return_line
        if frame.f_code == target_code:
            if event == 'return' and arg is None:
                last_return_line = (frame.f_code.co_filename, frame.f_lineno)
            return tracer
        return None
    sys.settrace(tracer)
    try:
        res = func(*args, **kwargs)
    finally:
        sys.settrace(None)
    return res, last_return_line

def build_snapshot_for(sym, cutoff_dt_ist):
    cutoff_utc = cutoff_dt_ist.astimezone(timezone.utc)
    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
                FROM candles c JOIN instruments i ON c.instrument_id = i.id
                WHERE i.symbol = %s AND c.interval = '1m' AND c.ts <= %s
                ORDER BY c.ts ASC
            """, (sym, cutoff_utc))
            rows = cur.fetchall()

    if not rows:
        return None, None, None, "no_candles"

    raw_candles = [
        CandleData(
            symbol=sym,
            ts=r[0].replace(tzinfo=timezone.utc) if r[0].tzinfo is None else r[0],
            open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]), volume=float(r[5])
        )
        for r in rows
    ]

    from core.engine import TradingEngine
    trade_date = cutoff_dt_ist.date()
    valid_candles = TradingEngine._filter_valid_warmup_candles(raw_candles, trade_date)
    # Match engine.py: exclude_in_progress=True using cycle time
    resampled = resample_1m_to_timeframe(valid_candles, timeframe="5m", exclude_in_progress=True, now=cutoff_utc)
    filtered = resampled

    if len(filtered) < 15:
        return None, None, None, "insufficient_5m_bars"

    highs = [c.high for c in filtered]
    lows = [c.low for c in filtered]
    closes = [c.close for c in filtered]
    volumes = [c.volume for c in filtered]
    opens = [c.open for c in filtered]

    today_bars = [c for c in filtered if c.ts.astimezone(IST).date() == trade_date]
    today_highs = [c.high for c in today_bars] if today_bars else None
    today_lows = [c.low for c in today_bars] if today_bars else None
    today_closes = [c.close for c in today_bars] if today_bars else None
    today_volumes = [c.volume for c in today_bars] if today_bars else None
    today_opens = [c.open for c in today_bars] if today_bars else None

    prior_close = None
    prior_bars = [c for c in filtered if c.ts.astimezone(IST).date() < trade_date]
    if prior_bars:
        prior_close = prior_bars[-1].close

    session_opens_0915 = False
    if today_bars:
        first_bar_ist = today_bars[0].ts.astimezone(IST)
        session_opens_0915 = (first_bar_ist.hour == 9 and first_bar_ist.minute == 15)

    daily_h, daily_l, daily_c = [], [], []
    if prior_bars:
        by_day = {}
        for c in prior_bars:
            d = c.ts.astimezone(IST).date()
            by_day.setdefault(d, []).append(c)
        for d, b_list in sorted(by_day.items()):
            daily_h.append(max(b.high for b in b_list))
            daily_l.append(min(b.low for b in b_list))
            daily_c.append(b_list[-1].close)

    if len(daily_c) < 15:
        pad = 15 - len(daily_c)
        base_p = closes[0] if closes else 100.0
        daily_h = [base_p * 1.015] * pad + daily_h
        daily_l = [base_p * 0.985] * pad + daily_l
        daily_c = [base_p] * pad + daily_c

    snap = compute_snapshot(
        symbol=sym, highs=highs, lows=lows, closes=closes, volumes=volumes, opens=opens,
        today_highs=today_highs, today_lows=today_lows, today_closes=today_closes,
        today_volumes=today_volumes, today_opens=today_opens, prior_close=prior_close,
        daily_highs=daily_h, daily_lows=daily_l, daily_closes=daily_c,
        session_opens_at_0915=session_opens_0915,
    )
    return snap, filtered, volumes, None

def run_instrumented_table(mode="fresh"):
    print(f"\n==========================================================================================")
    print(f"INSTRUMENTED GATE TABLE (Mode: {mode.upper()} RegimeClassifier)")
    print(f"==========================================================================================")
    header = f"{'sym':<5} {'time':<6} {'regime':<14} {'strategy':<18} {'result':<8} {'file:line':<32} {'code_at_return'}"
    print(header)
    print("-" * 125)

    shared_clf = RegimeClassifier() if mode == "shared" else None

    for sym in SYMBOLS:
        for t_str in TIMES:
            hh, mm = map(int, t_str.split(":"))
            cutoff_dt_ist = datetime(2026, 11, 12, hh, mm, 0, tzinfo=IST)
            snap, filtered, volumes, err = build_snapshot_for(sym, cutoff_dt_ist)
            if err:
                print(f"{sym:<5} {t_str:<6} {'ERR':<14} {'all':<18} {'ERR':<8} {err}")
                continue

            if mode == "fresh":
                clf = RegimeClassifier()
                reg = clf.classify([snap], symbol=sym)
            else:
                reg = shared_clf.classify([snap], symbol=sym)

            recent_vol = volumes[-1] if volumes else 0.0
            avg_vol = sum(volumes[-20:]) / 20.0 if len(volumes) >= 20 else (sum(volumes) / max(1, len(volumes)))

            strats = [
                ("orb", ORBStrategy(equity=100000.0)),
                ("vwap_pullback", VWAPPullbackStrategy(equity=100000.0)),
                ("momentum", MomentumStrategy(equity=100000.0)),
                ("donchian_breakout", DonchianBreakoutStrategy(equity=100000.0)),
                ("mean_reversion", MeanReversionStrategy(equity=100000.0)),
                ("breakout", BreakoutStrategy(equity=100000.0)),
            ]

            for s_name, strat in strats:
                if hasattr(strat, "set_volume_context"):
                    strat.set_volume_context(recent_vol, avg_vol)

                prop, line_info = trace_return_none(strat.generate, sym, snap, reg)
                if prop is not None:
                    res_str = prop.side
                    loc_str = "PASSED"
                    code_str = f"qty={prop.requested_qty} sl={prop.sl} tp={prop.tp}"
                else:
                    res_str = "None"
                    if line_info:
                        fn, lno = line_info
                        base_fn = os.path.basename(fn)
                        loc_str = f"{base_fn}:{lno}"
                        code_str = linecache.getline(fn, lno).strip()
                    else:
                        loc_str = "unknown"
                        code_str = ""

                print(f"{sym:<5} {t_str:<6} {reg.regime_label:<14} {s_name:<18} {res_str:<8} {loc_str:<32} {code_str}")

if __name__ == "__main__":
    # 1. Run with fresh classifier (reproducing Phase 2 independent cycle evaluation)
    run_instrumented_table(mode="fresh")
    # 2. Run with shared classifier (explaining Phase 2d debouncer lag)
    run_instrumented_table(mode="shared")
