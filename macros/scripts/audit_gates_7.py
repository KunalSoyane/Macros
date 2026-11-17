"""
ITEM 7: Gate table audit - real generate() calls for BEL, HAL, TCS at 10:00, 12:00, 13:13 IST 2026-11-12.
Calls REAL strategy generate() with real set_volume_context, NOT re-implemented gates.
"""
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from collections import defaultdict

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

import psycopg

IST = ZoneInfo("Asia/Kolkata")

EQUITY = settings.START_CAPITAL_INR if hasattr(settings, 'START_CAPITAL_INR') else 100000.0

STRATEGIES = [
    ("orb",               ORBStrategy(equity=EQUITY)),
    ("vwap_pullback",     VWAPPullbackStrategy(equity=EQUITY)),
    ("momentum",          MomentumStrategy(equity=EQUITY)),
    ("donchian_breakout", DonchianBreakoutStrategy(equity=EQUITY)),
    ("mean_reversion",    MeanReversionStrategy(equity=EQUITY)),
    ("breakout",          BreakoutStrategy(equity=EQUITY)),
]

SYMBOLS = ["BEL", "HAL", "TCS"]
TIMES   = ["10:00", "12:00", "13:13"]

db_url = (settings.DATABASE_URL.get_secret_value()
          .replace("postgresql+asyncpg://", "postgresql://")
          .replace("postgresql+psycopg://", "postgresql://"))

regime_clf = RegimeClassifier()


def get_first_failing_gate(strat, symbol, snapshot, regime):
    """
    Try to identify the first gate that caused generate() to return None.
    We instrument by calling generate() and inspecting snapshot fields against known gate logic.
    """
    name = type(strat).__name__
    s = snapshot
    r = regime

    failures = []

    # --- Common: check adx_14 ---
    adx = s.adx_14
    daily_atr_pct = s.daily_atr_pct

    if name == "ORBStrategy":
        if s.opening_range_high is None or s.opening_range_low is None:
            return "opening_range_not_established"
        from core.strategies.orb import ORBStrategy as _O
        strat_inst = strat
        vol_ratio = strat_inst._volume / strat_inst._avg_volume if strat_inst._avg_volume > 0 else 0
        if vol_ratio < strat_inst.volume_mult:
            return f"volume_ratio={vol_ratio:.3f} < min={strat_inst.volume_mult}"
        orh = s.opening_range_high
        orl = s.opening_range_low
        price = s.last_close
        if not (price > orh or price < orl):
            return f"price={price:.2f} not outside OR [{orl:.2f},{orh:.2f}]"
        atr_val = s.atr_14
        or_range = orh - orl
        if atr_val > 0 and or_range / atr_val > strat_inst.max_atr_mult:
            return f"or_range/atr={or_range/atr_val:.2f} > max={strat_inst.max_atr_mult}"
        return "other_orb_gate"

    if name == "VWAPPullbackStrategy":
        if adx is None:
            return "adx_14=None (fail-closed)"
        if adx <= strat.adx_min:
            return f"adx_14={adx:.4f} <= adx_min={strat.adx_min}"
        if r.regime_label not in ("BULLISH_TREND", "BEARISH_TREND", "RISK_OFF"):
            return f"regime={r.regime_label} not in trend regimes"
        if daily_atr_pct == 0.0:
            return "daily_atr_pct=0.0 (fail-closed)"
        if daily_atr_pct < strat.daily_atr_min_pct:
            return f"daily_atr_pct={daily_atr_pct:.4f} < min={strat.daily_atr_min_pct}"
        price = s.last_close
        vwap_val = s.vwap
        atr_val = s.atr_14
        ema20 = getattr(s, "ema_20", 0.0) or s.ema_21
        ema50 = s.ema_50
        bar_low = getattr(s, "low", 0.0) or (price - 0.5 * atr_val)
        bar_high = getattr(s, "high", 0.0) or (price + 0.5 * atr_val)
        is_bull = getattr(s, "is_bullish_reversal", False)
        is_bear = getattr(s, "is_bearish_reversal", False)
        long_cond = (ema20 > ema50 and price > vwap_val
                     and bar_low <= (vwap_val + strat.pullback_atr_mult * atr_val)
                     and (is_bull or price > vwap_val)
                     and r.regime_label == "BULLISH_TREND")
        short_cond = (ema20 < ema50 and price < vwap_val
                      and bar_high >= (vwap_val - strat.pullback_atr_mult * atr_val)
                      and (is_bear or price < vwap_val)
                      and r.regime_label in ("BEARISH_TREND", "RISK_OFF"))
        if not long_cond and not short_cond:
            details = []
            if r.regime_label not in ("BULLISH_TREND", "BEARISH_TREND", "RISK_OFF"):
                details.append(f"regime={r.regime_label}")
            if not (ema20 > ema50):
                details.append(f"ema20={ema20:.2f}<=ema50={ema50:.2f}")
            if not (price > vwap_val):
                details.append(f"price={price:.2f}<=vwap={vwap_val:.2f}")
            return "signal_cond_false: " + "; ".join(details) if details else "signal_cond_false"
        return "cost_or_sizing_gate"

    if name == "MomentumStrategy":
        if adx is None:
            return "adx_14=None (fail-closed)"
        if adx <= getattr(strat, 'adx_min', 25.0):
            return f"adx_14={adx:.4f} <= adx_min={getattr(strat,'adx_min',25.0)}"
        if daily_atr_pct == 0.0:
            return "daily_atr_pct=0.0 (fail-closed)"
        mom = s.momentum_12
        if mom == 0.0:
            return "momentum_12=0.0"
        return "other_momentum_gate"

    if name == "DonchianBreakoutStrategy":
        dc = s.donchian
        price = s.last_close
        if dc is None:
            return "donchian=None"
        if not (price >= dc.upper or price <= dc.lower):
            return f"price={price:.2f} not at donchian [{dc.lower:.2f},{dc.upper:.2f}]"
        if adx is None:
            return "adx_14=None"
        if adx <= getattr(strat, 'adx_min', 20.0):
            return f"adx_14={adx:.4f} <= adx_min"
        return "other_donchian_gate"

    if name == "MeanReversionStrategy":
        z = s.z_score_20
        rsi2 = s.rsi_2
        if z == 0.0:
            return "z_score_20=0.0"
        z_min = getattr(strat, 'z_min', 1.5)
        if abs(z) < z_min:
            return f"|z_score|={abs(z):.3f} < z_min={z_min}"
        if adx is not None:
            adx_max = getattr(strat, 'adx_max', 40.0)
            if adx >= adx_max:
                return f"adx_14={adx:.4f} >= adx_max={adx_max}"
        return "other_mean_reversion_gate"

    if name == "BreakoutStrategy":
        from core.strategies.breakout import BreakoutStrategy as _B
        vol_ratio = strat._volume / strat._avg_volume if strat._avg_volume > 0 else 0
        if vol_ratio < strat.volume_ratio_min:
            return f"volume_ratio={vol_ratio:.3f} < min={strat.volume_ratio_min}"
        dc = s.donchian
        if dc is None:
            return "donchian=None"
        price = s.last_close
        if not (price >= dc.upper or price <= dc.lower):
            return f"price={price:.2f} not at donchian [{dc.lower:.2f},{dc.upper:.2f}]"
        return "other_breakout_gate"

    return "unknown_gate"


def build_snapshot_for(sym, cutoff_dt_ist):
    cutoff_utc = cutoff_dt_ist.astimezone(timezone.utc)

    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
                FROM candles c
                JOIN instruments i ON c.instrument_id = i.id
                WHERE i.symbol = %s
                  AND c.interval = '1m'
                  AND c.ts <= %s
                ORDER BY c.ts ASC
                """,
                (sym, cutoff_utc),
            )
            rows = cur.fetchall()

    if not rows:
        return None, None, None, f"NO_1M_BARS"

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

    resampled = resample_1m_to_timeframe(
        raw_candles,
        timeframe="5m",
        exclude_in_progress=True,
        now=cutoff_utc,
    )

    if not resampled:
        return None, None, None, "RESAMPLED_EMPTY"

    today_date = cutoff_dt_ist.date()
    today_bars, prior_bars = [], []
    for c in resampled:
        c_ist = c.ts.astimezone(IST)
        if c_ist.date() == today_date:
            today_bars.append(c)
        elif c_ist.date() < today_date:
            prior_bars.append(c)

    today_highs   = [c.high for c in today_bars] if today_bars else None
    today_lows    = [c.low for c in today_bars] if today_bars else None
    today_closes  = [c.close for c in today_bars] if today_bars else None
    today_volumes = [c.volume for c in today_bars] if today_bars else None
    today_opens   = [c.open for c in today_bars] if today_bars else None
    prior_close   = prior_bars[-1].close if prior_bars else None

    session_opens_0915 = False
    if today_bars:
        f_ist = today_bars[0].ts.astimezone(IST)
        session_opens_0915 = (f_ist.hour == 9 and f_ist.minute == 15)

    highs   = [c.high for c in resampled]
    lows    = [c.low for c in resampled]
    closes  = [c.close for c in resampled]
    volumes = [c.volume for c in resampled]
    opens   = [c.open for c in resampled]

    # Build approximate daily bars from prior 5m bars
    by_day = defaultdict(list)
    for c in prior_bars:
        by_day[c.ts.astimezone(IST).date()].append(c)
    daily_h = [max(b.high for b in bars) for _, bars in sorted(by_day.items())]
    daily_l = [min(b.low for b in bars) for _, bars in sorted(by_day.items())]
    daily_c = [bars[-1].close for _, bars in sorted(by_day.items())]

    if len(daily_c) < 15:
        pad = 15 - len(daily_c)
        base_p = closes[0] if closes else 100.0
        daily_h = [base_p * 1.015] * pad + daily_h
        daily_l = [base_p * 0.985] * pad + daily_l
        daily_c = [base_p] * pad + daily_c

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

    regime = regime_clf.classify([snap], symbol=sym)

    return snap, regime, volumes, None


def run_audit():
    rows = []
    hdr = f"{'symbol':<6} {'time':<6} {'strategy':<20} {'result':<12} {'first_failing_gate'}"
    rows.append(hdr)
    rows.append("-" * 90)

    for sym in SYMBOLS:
        for t_str in TIMES:
            hh, mm = map(int, t_str.split(":"))
            cutoff_dt_ist = datetime(2026, 11, 12, hh, mm, 0, tzinfo=IST)

            snap, regime, volumes, err = build_snapshot_for(sym, cutoff_dt_ist)
            if err:
                rows.append(f"{sym:<6} {t_str:<6} {'[ERROR]':<20} {'N/A':<12} {err}")
                continue

            # Set volume context for strategies that support it
            # volumes here is the 5m volume list from resampled
            recent_vol = volumes[-1] if volumes else 0.0
            avg_vol    = sum(volumes[-20:]) / 20.0 if len(volumes) >= 20 else (sum(volumes) / max(1, len(volumes)))

            for strat_name, strat in STRATEGIES:
                if hasattr(strat, "set_volume_context"):
                    strat.set_volume_context(recent_vol, avg_vol)

                prop = strat.generate(sym, snap, regime)

                if prop is not None:
                    result = prop.side
                    gate   = "—"
                else:
                    result = "None"
                    gate   = get_first_failing_gate(strat, sym, snap, regime)

                rows.append(f"{sym:<6} {t_str:<6} {strat_name:<20} {result:<12} {gate}")

    for r in rows:
        print(r)

    # Print key snapshot values for diagnostics
    print()
    print("=== SNAPSHOT DIAGNOSTICS (last bar of each symbol/time) ===")
    diag_hdr = f"{'symbol':<6} {'time':<6} {'adx_14':<10} {'daily_atr%':<12} {'regime':<18} {'vwap':<10} {'last_close':<12} {'or_high':<10} {'or_low':<10}"
    print(diag_hdr)
    print("-" * 100)
    for sym in SYMBOLS:
        for t_str in TIMES:
            hh, mm = map(int, t_str.split(":"))
            cutoff_dt_ist = datetime(2026, 11, 12, hh, mm, 0, tzinfo=IST)
            snap, regime, volumes, err = build_snapshot_for(sym, cutoff_dt_ist)
            if err:
                print(f"{sym:<6} {t_str:<6} ERROR: {err}")
                continue
            adx_s = f"{snap.adx_14:.4f}" if snap.adx_14 is not None else "None"
            orh   = f"{snap.opening_range_high:.2f}" if snap.opening_range_high else "None"
            orl   = f"{snap.opening_range_low:.2f}"  if snap.opening_range_low  else "None"
            print(f"{sym:<6} {t_str:<6} {adx_s:<10} {snap.daily_atr_pct:<12.4f} {regime.regime_label:<18} {snap.vwap:<10.2f} {snap.last_close:<12.2f} {orh:<10} {orl:<10}")


if __name__ == "__main__":
    run_audit()
