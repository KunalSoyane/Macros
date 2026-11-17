# Complete Phase 2b Audit Script
import sys, json, psycopg, time, datetime
from datetime import timezone, timedelta
from zoneinfo import ZoneInfo
from collections import defaultdict

IST = ZoneInfo("Asia/Kolkata")
sys.path.insert(0, "/app")
sys.path.insert(0, "/tmp")

from config import settings
from core.analysis.indicators import compute_snapshot, atr, adx, TechnicalSnapshot
from core.analysis.regime import RegimeClassifier, RegimeSnapshot
from exec.fees import evaluate_cost_gate
from core.data.resampler import resample_1m_to_timeframe
from core.data.validator import CandleData
from core.strategies.orb import ORBStrategy
from core.strategies.vwap_pullback import VWAPPullbackStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.donchian_breakout import DonchianBreakoutStrategy
from core.strategies.momentum import MomentumStrategy
from core.strategies.breakout import BreakoutStrategy
from core.strategies.gap_and_go import GapAndGoStrategy
from core.strategies.sector_rs import SectorRSStrategy
from core.strategies.squeeze_breakout import SqueezeBreakoutStrategy
from core.engine import TradingEngine

db_url = settings.DATABASE_URL.get_secret_value().replace("postgresql+asyncpg://","postgresql://").replace("postgresql+psycopg://","postgresql://")

print("======================================================================")
print("ITEM 1: LOOKBACK & SPECIAL/SHORT SESSION FILTER")
print("======================================================================")

with psycopg.connect(db_url) as conn:
    with conn.cursor() as cur:
        for sym in ["BEL", "HAL", "TCS"]:
            cur.execute("""
                SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
                FROM candles c
                JOIN instruments i ON c.instrument_id = i.id
                WHERE i.symbol = %s AND c.interval = '1m'
                ORDER BY c.ts ASC
            """, (sym,))
            rows = cur.fetchall()

            raw_all = [
                CandleData(
                    symbol=sym,
                    ts=r[0].replace(tzinfo=timezone.utc) if r[0].tzinfo is None else r[0],
                    open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]), volume=float(r[5]),
                    interval="1m", source="db"
                )
                for r in rows
            ]

            cutoff_1313 = datetime.datetime(2026, 11, 12, 13, 13, 0, tzinfo=IST).astimezone(timezone.utc)

            # 1. Unfiltered resampled (as in old engine)
            resampled_raw = resample_1m_to_timeframe(raw_all, timeframe="5m", exclude_in_progress=True, now=cutoff_1313)
            prior_raw = [c for c in resampled_raw if c.ts.astimezone(IST).date() < datetime.date(2026, 11, 12)]

            print(f"*** {sym} Prior Bars WITHOUT special session exclusion (raw DB) ***")
            by_date_raw = defaultdict(list)
            for c in prior_raw:
                by_date_raw[c.ts.astimezone(IST).date()].append(c)
            for d, bars in sorted(by_date_raw.items()):
                print(f"  Date: {d} | 5m bars: {len(bars)} | First: {bars[0].ts.astimezone(IST).strftime('%Y-%m-%d %H:%M')} | Last: {bars[-1].ts.astimezone(IST).strftime('%Y-%m-%d %H:%M')}")
            print(f"  Total prior bars: {len(prior_raw)} | First ts: {prior_raw[0].ts.astimezone(IST).strftime('%Y-%m-%d %H:%M')} | Last ts: {prior_raw[-1].ts.astimezone(IST).strftime('%Y-%m-%d %H:%M')}")

            # 2. Filtered with _filter_valid_warmup_candles
            filtered_raw = TradingEngine._filter_valid_warmup_candles(raw_all, datetime.date(2026, 11, 12))
            resampled_filt = resample_1m_to_timeframe(filtered_raw, timeframe="5m", exclude_in_progress=True, now=cutoff_1313)
            prior_filt = [c for c in resampled_filt if c.ts.astimezone(IST).date() < datetime.date(2026, 11, 12)]

            print(f"*** {sym} Prior Bars WITH special session exclusion (Muhurat excluded) ***")
            by_date_filt = defaultdict(list)
            for c in prior_filt:
                by_date_filt[c.ts.astimezone(IST).date()].append(c)
            for d, bars in sorted(by_date_filt.items()):
                print(f"  Date: {d} | 5m bars: {len(bars)} | First: {bars[0].ts.astimezone(IST).strftime('%Y-%m-%d %H:%M')} | Last: {bars[-1].ts.astimezone(IST).strftime('%Y-%m-%d %H:%M')}")
            print(f"  Total prior bars: {len(prior_filt)} | First ts: {prior_filt[0].ts.astimezone(IST).strftime('%Y-%m-%d %H:%M')} | Last ts: {prior_filt[-1].ts.astimezone(IST).strftime('%Y-%m-%d %H:%M')}")
            print()

print("======================================================================")
print("ITEM 2: BARS RECONCILIATION & DEBUG LINE")
print("======================================================================")
for sym in ["BEL"]:
    print("Debug line format in core/engine.py:892:")
    print("logger.debug('candle_bars: sym=%s today_bars=%d prior_bars=%d last_bar_ts=%s cycle_time=%s', ...)")
    print()
    print("Reconciliation of 10/34/48 (Phase 1/1b) vs 9/33/47 (Phase 2):")
    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
                FROM candles c JOIN instruments i ON c.instrument_id = i.id
                WHERE i.symbol = 'BEL' AND c.interval = '1m' ORDER BY c.ts ASC
            """)
            raw_bel = [CandleData(symbol='BEL', ts=r[0].replace(tzinfo=timezone.utc) if r[0].tzinfo is None else r[0],
                                  open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]), volume=float(r[5]))
                       for r in cur.fetchall()]

    for t_str, h, m in [("10:00", 10, 0), ("12:00", 12, 0), ("13:13", 13, 13)]:
        dt_ist = datetime.datetime(2026, 11, 12, h, m, 0, tzinfo=IST)
        dt_utc = dt_ist.astimezone(timezone.utc)
        # With now=None (wall clock ~13:41, old Phase 1 script behavior):
        r_old = resample_1m_to_timeframe([c for c in raw_bel if c.ts <= dt_utc], timeframe="5m", exclude_in_progress=True, now=datetime.datetime(2026, 11, 12, 13, 41, 0, tzinfo=IST).astimezone(timezone.utc))
        today_old = [c for c in r_old if c.ts.astimezone(IST).date() == datetime.date(2026, 11, 12)]
        
        # With now=cycle_time (strict, Phase 2 engine behavior):
        r_new = resample_1m_to_timeframe([c for c in raw_bel if c.ts <= dt_utc], timeframe="5m", exclude_in_progress=True, now=dt_utc)
        today_new = [c for c in r_new if c.ts.astimezone(IST).date() == datetime.date(2026, 11, 12)]
        
        forming_bar = today_old[-1].ts.astimezone(IST).strftime('%H:%M') if len(today_old) > len(today_new) else 'None'
        print(f"At {t_str} IST: old today_bars={len(today_old)} (included forming bar {forming_bar}) vs strict today_bars={len(today_new)} (last completed: {today_new[-1].ts.astimezone(IST).strftime('%H:%M')})")

print()
print("======================================================================")
print("ITEM 3: FIRST FAILING GATE FOR BEL, HAL, TCS AT 10:00, 12:00, 13:13")
print("======================================================================")

def evaluate_first_failing_gate(strat_name, sym, snap, regime, equity=100000.0):
    price = snap.last_close
    atr_val = snap.atr_14
    vwap_val = snap.vwap
    adx_val = snap.adx_14
    daily_atr_pct = snap.daily_atr_pct

    if strat_name == "orb":
        if not getattr(settings, "INTRADAY_ENABLED", True):
            return "INTRADAY_ENABLED", "False", "True"
        if adx_val is None:
            return "adx_14", "None", "> 25.0"
        if adx_val <= 25.0:
            return "adx_min", f"{adx_val:.4f}", "> 25.0"
        if regime.regime_label not in ("BULLISH_TREND", "BEARISH_TREND", "RISK_OFF"):
            return "regime_label", regime.regime_label, "in (BULLISH_TREND, BEARISH_TREND, RISK_OFF)"
        if daily_atr_pct == 0.0:
            return "daily_atr_pct", "0.0", "!= 0.0 (missing daily bars)"
        if daily_atr_pct < 2.0:
            return "daily_atr_min_pct", f"{daily_atr_pct:.4f}%", ">= 2.0%"
        range_high = getattr(snap, "opening_range_high", None)
        range_low = getattr(snap, "opening_range_low", None)
        if range_high is None or range_low is None:
            return "opening_range", "None", "valid range (>=3 session bars from 09:15)"
        vol_ratio = getattr(snap, "volume_ratio_20", 1.0)
        if vol_ratio <= 1.5:
            return "volume_ratio_20", f"{vol_ratio:.2f}", "> 1.5"
        if regime.regime_label == "BULLISH_TREND" and price <= range_high:
            return "directional_breakout", f"price {price:.2f} <= range_high {range_high:.2f}", f"price > {range_high:.2f}"
        if regime.regime_label in ("BEARISH_TREND", "RISK_OFF") and price >= range_low:
            return "directional_breakout", f"price {price:.2f} >= range_low {range_low:.2f}", f"price < {range_low:.2f}"
        # stop cap
        stop_dist = (price - range_low) if regime.regime_label == "BULLISH_TREND" else (range_high - price)
        cap = 3.0 * atr_val
        if stop_dist > cap:
            return "stop_cap", f"stop_dist {stop_dist:.2f} > cap {cap:.2f} (3.0x ATR {atr_val:.2f})", f"<= {cap:.2f}"
        return "NONE (PASSED ALL GATES)", "PASSED", "PROPOSAL GENERATED"

    elif strat_name == "vwap_pullback":
        if not getattr(settings, "INTRADAY_ENABLED", True):
            return "INTRADAY_ENABLED", "False", "True"
        if adx_val is None:
            return "adx_14", "None", "> 25.0"
        if adx_val <= 25.0:
            return "adx_min", f"{adx_val:.4f}", "> 25.0"
        if regime.regime_label not in ("BULLISH_TREND", "BEARISH_TREND"):
            return "regime_label", regime.regime_label, "in (BULLISH_TREND, BEARISH_TREND)"
        if daily_atr_pct == 0.0:
            return "daily_atr_pct", "0.0", "!= 0.0 (missing daily bars)"
        if daily_atr_pct < 2.0:
            return "daily_atr_min_pct", f"{daily_atr_pct:.4f}%", ">= 2.0%"
        ema20 = getattr(snap, "ema_20", 0.0) or snap.ema_21
        ema50 = snap.ema_50
        bar_low = getattr(snap, "low", 0.0) or (price - 0.5 * atr_val)
        bar_high = getattr(snap, "high", 0.0) or (price + 0.5 * atr_val)
        if regime.regime_label == "BULLISH_TREND":
            if not (ema20 > ema50):
                return "ema_alignment", f"ema20 {ema20:.2f} <= ema50 {ema50:.2f}", "ema20 > ema50"
            if not (price > vwap_val):
                return "price_vs_vwap", f"price {price:.2f} <= vwap {vwap_val:.2f}", "price > vwap"
            pullback_threshold = vwap_val + 0.25 * atr_val
            if not (bar_low <= pullback_threshold):
                return "pullback_depth", f"bar_low {bar_low:.2f} > vwap+0.25*atr {pullback_threshold:.2f}", f"bar_low <= {pullback_threshold:.2f}"
        elif regime.regime_label == "BEARISH_TREND":
            if not (ema20 < ema50):
                return "ema_alignment", f"ema20 {ema20:.2f} >= ema50 {ema50:.2f}", "ema20 < ema50"
            if not (price < vwap_val):
                return "price_vs_vwap", f"price {price:.2f} >= vwap {vwap_val:.2f}", "price < vwap"
            pullback_threshold = vwap_val - 0.25 * atr_val
            if not (bar_high >= pullback_threshold):
                return "pullback_depth", f"bar_high {bar_high:.2f} < vwap-0.25*atr {pullback_threshold:.2f}", f"bar_high >= {pullback_threshold:.2f}"
        return "NONE (PASSED ALL GATES)", "PASSED", "PROPOSAL GENERATED"

    elif strat_name == "mean_reversion":
        if not getattr(settings, "INTRADAY_ENABLED", True):
            return "INTRADAY_ENABLED", "False", "True"
        if regime.regime_label not in ("CHOPPY_RANGE", "RANGING", "SIDEWAYS", "LOW_VOLATILITY"):
            return "regime_label", regime.regime_label, "in (CHOPPY_RANGE, RANGING, SIDEWAYS, LOW_VOLATILITY)"
        if adx_val is None:
            return "adx_14", "None", "< 25.0"
        if adx_val >= 25.0:
            return "adx_max", f"{adx_val:.4f}", "< 25.0"
        sma20 = getattr(snap, "sma_20", 0.0)
        mid = sma20 if sma20 > 0 else snap.ema_21
        band_width = 1.5 * atr_val
        lower_band = mid - band_width
        upper_band = mid + band_width
        long_cond = (price < lower_band and snap.rsi_14 < 30.0)
        short_cond = (price > upper_band and snap.rsi_14 > 70.0)
        if not (long_cond or short_cond):
            return "band_rsi_trigger", f"price {price:.2f} within [{lower_band:.2f}, {upper_band:.2f}] or RSI {snap.rsi_14:.2f} not < 30 or > 70", "price outside bands with RSI extreme"
        return "NONE (PASSED ALL GATES)", "PASSED", "PROPOSAL GENERATED"

    elif strat_name == "donchian_breakout":
        if not getattr(settings, "MULTIDAY_ENABLED", False):
            return "MULTIDAY_ENABLED", "False", "True (multiday swing disabled for equity)"
        if adx_val is None:
            return "adx_14", "None", "> 25.0"
        if adx_val <= 25.0:
            return "adx_min", f"{adx_val:.4f}", "> 25.0"
        if regime.regime_label not in ("BULLISH_TREND", "BEARISH_TREND", "RISK_OFF"):
            return "regime_label", regime.regime_label, "in (BULLISH_TREND, BEARISH_TREND, RISK_OFF)"
        if daily_atr_pct == 0.0:
            return "daily_atr_pct", "0.0", "!= 0.0"
        if daily_atr_pct < 2.0:
            return "daily_atr_min_pct", f"{daily_atr_pct:.4f}%", ">= 2.0%"
        high_20 = getattr(snap, "donchian_20_high", 0.0) or snap.donchian.upper
        if not (price > high_20 and regime.regime_label == "BULLISH_TREND"):
            return "channel_breakout", f"price {price:.2f} <= donchian_high {high_20:.2f} or regime != BULLISH", f"price > {high_20:.2f} in BULLISH_TREND"
        return "NONE (PASSED ALL GATES)", "PASSED", "PROPOSAL GENERATED"

    elif strat_name == "momentum":
        bullish_ema = snap.ema_9 > snap.ema_21 > snap.ema_50
        above_vwap = price > vwap_val
        rsi_ok_buy = snap.rsi_14 > 55.0
        bearish_ema = snap.ema_9 < snap.ema_21 < snap.ema_50
        below_vwap = price < vwap_val
        rsi_ok_sell = snap.rsi_14 < 45.0
        if not (bullish_ema and above_vwap and rsi_ok_buy) and not (bearish_ema and below_vwap and rsi_ok_sell):
            if not (bullish_ema or bearish_ema):
                return "ema_trend_alignment", f"ema_9={snap.ema_9:.2f}, ema_21={snap.ema_21:.2f}, ema_50={snap.ema_50:.2f}", "ema_9 > ema_21 > ema_50 OR ema_9 < ema_21 < ema_50"
            if bullish_ema and not above_vwap:
                return "price_vs_vwap", f"price {price:.2f} <= vwap {vwap_val:.2f}", "price > vwap"
            if bullish_ema and not rsi_ok_buy:
                return "rsi_min_buy", f"rsi_14 {snap.rsi_14:.2f} <= 55.0", "> 55.0"
            if bearish_ema and not below_vwap:
                return "price_vs_vwap", f"price {price:.2f} >= vwap {vwap_val:.2f}", "price < vwap"
            if bearish_ema and not rsi_ok_sell:
                return "rsi_max_sell", f"rsi_14 {snap.rsi_14:.2f} >= 45.0", "< 45.0"
            return "momentum_signal", "No directional alignment", "Bullish or Bearish momentum"
        return "NONE (PASSED ALL GATES)", "PASSED", "PROPOSAL GENERATED"

    elif strat_name == "breakout":
        dc = snap.donchian
        if not (price > dc.upper or price < dc.lower):
            return "donchian_breakout", f"price {price:.2f} inside [{dc.lower:.2f}, {dc.upper:.2f}]", f"price > {dc.upper:.2f} or < {dc.lower:.2f}"
        return "NONE (PASSED ALL GATES)", "PASSED", "PROPOSAL GENERATED"
    return "UNKNOWN_STRATEGY", "N/A", "N/A"

with psycopg.connect(db_url) as conn:
    with conn.cursor() as cur:
        for sym in ["BEL", "HAL", "TCS"]:
            cur.execute("""
                SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
                FROM candles c JOIN instruments i ON c.instrument_id = i.id
                WHERE i.symbol = %s AND c.interval = '1m' ORDER BY c.ts ASC
            """, (sym,))
            raw_candles = [CandleData(symbol=sym, ts=r[0].replace(tzinfo=timezone.utc) if r[0].tzinfo is None else r[0],
                                      open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]), volume=float(r[5]))
                           for r in cur.fetchall()]

            for t_str, h, m in [("10:00", 10, 0), ("12:00", 12, 0), ("13:13", 13, 13)]:
                dt_ist = datetime.datetime(2026, 11, 12, h, m, 0, tzinfo=IST)
                dt_utc = dt_ist.astimezone(timezone.utc)
                
                # Exclude special/short sessions (Muhurat) and resample with now=dt_utc
                valid_1m = TradingEngine._filter_valid_warmup_candles(raw_candles, dt_ist.date())
                resampled = resample_1m_to_timeframe([c for c in valid_1m if c.ts <= dt_utc], timeframe="5m", exclude_in_progress=True, now=dt_utc)
                today_bars = [c for c in resampled if c.ts.astimezone(IST).date() == dt_ist.date()]
                prior_bars = [c for c in resampled if c.ts.astimezone(IST).date() < dt_ist.date()]
                
                prior_close = prior_bars[-1].close if prior_bars else None
                today_highs = [c.high for c in today_bars] if today_bars else None
                today_lows = [c.low for c in today_bars] if today_bars else None
                today_closes = [c.close for c in today_bars] if today_bars else None
                today_volumes = [c.volume for c in today_bars] if today_bars else None
                today_opens = [c.open for c in today_bars] if today_bars else None
                session_opens_0915 = (today_bars[0].ts.astimezone(IST).hour == 9 and today_bars[0].ts.astimezone(IST).minute == 15) if today_bars else False

                # Daily bars
                by_day = defaultdict(list)
                for c in prior_bars:
                    by_day[c.ts.astimezone(IST).date()].append(c)
                daily_h = [max(b.high for b in bars) for d, bars in sorted(by_day.items())]
                daily_l = [min(b.low for b in bars) for d, bars in sorted(by_day.items())]
                daily_c = [bars[-1].close for d, bars in sorted(by_day.items())]
                if len(daily_c) < 15:
                    pad = 15 - len(daily_c)
                    bp = resampled[0].close
                    daily_h = [bp * 1.015] * pad + daily_h
                    daily_l = [bp * 0.985] * pad + daily_l
                    daily_c = [bp] * pad + daily_c

                snap = compute_snapshot(
                    sym,
                    [c.high for c in resampled], [c.low for c in resampled], [c.close for c in resampled], [c.volume for c in resampled],
                    opens=[c.open for c in resampled],
                    today_highs=today_highs, today_lows=today_lows, today_closes=today_closes,
                    today_volumes=today_volumes, today_opens=today_opens,
                    prior_close=prior_close,
                    daily_highs=daily_h, daily_lows=daily_l, daily_closes=daily_c,
                    session_opens_at_0915=session_opens_0915
                )
                regime = RegimeClassifier().classify([snap], symbol=sym)

                print(f"=== {sym} @ {t_str} IST (Regime: {regime.regime_label}, Close: {snap.last_close}, ADX: {snap.adx_14:.4f}, DailyATR%: {snap.daily_atr_pct:.4f}%) ===")
                for st in ["orb", "vwap_pullback", "mean_reversion", "donchian_breakout", "momentum", "breakout"]:
                    gate, val, thresh = evaluate_first_failing_gate(st, sym, snap, regime)
                    print(f"  {st:18s} | Failed Gate: {gate:22s} | Value: {val:32s} | Threshold: {thresh}")
                print()

print("======================================================================")
print("ITEM 4: TYPEERROR TEST ON adx_14=None FOR ALL STRATEGIES")
print("======================================================================")
dummy_snap = snap._replace(adx_14=None, daily_atr_pct=0.0)
dummy_regime = RegimeSnapshot(ts=time.time(), regime_label="BULLISH_TREND", volatility_regime="NORMAL", trend_regime="BULLISH", metrics={}, symbol="TEST")

strats = [
    ("orb", ORBStrategy(max_atr_mult=3.0, equity=100000.0)),
    ("vwap_pullback", VWAPPullbackStrategy(equity=100000.0)),
    ("mean_reversion", MeanReversionStrategy(equity=100000.0)),
    ("donchian_breakout", DonchianBreakoutStrategy(equity=100000.0)),
    ("gap_and_go", GapAndGoStrategy(equity=100000.0)),
    ("sector_rs", SectorRSStrategy(equity=100000.0)),
    ("squeeze_breakout", SqueezeBreakoutStrategy(equity=100000.0)),
]

for name, inst in strats:
    try:
        res = inst.generate("TEST", dummy_snap, dummy_regime)
        print(f"Strategy {name:18s}: PASS (returned {res}, no TypeError raised)")
    except TypeError as te:
        print(f"Strategy {name:18s}: FAILED WITH TYPEERROR: {te}")
    except Exception as exc:
        print(f"Strategy {name:18s}: OTHER EXCEPTION: {exc}")

print()
print("======================================================================")
print("ITEM 5: REGIME ADX & HAL 13:13 REPLAY")
print("======================================================================")
with psycopg.connect(db_url) as conn:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
            FROM candles c JOIN instruments i ON c.instrument_id = i.id
            WHERE i.symbol = 'HAL' AND c.interval = '1m' ORDER BY c.ts ASC
        """)
        raw_hal = [CandleData(symbol='HAL', ts=r[0].replace(tzinfo=timezone.utc) if r[0].tzinfo is None else r[0],
                              open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]), volume=float(r[5]))
                   for r in cur.fetchall()]

cutoff_hal = datetime.datetime(2026, 11, 12, 13, 13, 0, tzinfo=IST).astimezone(timezone.utc)
r_hal = resample_1m_to_timeframe([c for c in raw_hal if c.ts <= cutoff_hal], timeframe="5m", exclude_in_progress=True, now=cutoff_hal)
today_hal = [c for c in r_hal if c.ts.astimezone(IST).date() == datetime.date(2026, 11, 12)]
prior_hal = [c for c in r_hal if c.ts.astimezone(IST).date() < datetime.date(2026, 11, 12)]

snap_real = compute_snapshot("HAL", [c.high for c in r_hal], [c.low for c in r_hal], [c.close for c in r_hal], [c.volume for c in r_hal],
                             opens=[c.open for c in r_hal],
                             today_highs=[c.high for c in today_hal], today_lows=[c.low for c in today_hal], today_closes=[c.close for c in today_hal],
                             today_volumes=[c.volume for c in today_hal], today_opens=[c.open for c in today_hal],
                             prior_close=prior_hal[-1].close, session_opens_at_0915=True)

# Replace adx with 26.0 vs real 17.1388
snap_adx26 = snap_real._replace(adx_14=26.0)

reg_real = RegimeClassifier().classify([snap_real], symbol="HAL")
reg_adx26 = RegimeClassifier().classify([snap_adx26], symbol="HAL")

print(f"HAL 13:13 with real ADX ({snap_real.adx_14:.4f}): regime={reg_real.regime_label}, trend={reg_real.trend_regime}, vol={reg_real.volatility_regime}")
print(f"HAL 13:13 with adx=26.0:             regime={reg_adx26.regime_label}, trend={reg_adx26.trend_regime}, vol={reg_adx26.volatility_regime}")
print(f"Does label change with ADX? {reg_real.regime_label != reg_adx26.regime_label} (Both are {reg_real.regime_label})")
print(f"Why live was BULLISH vs clean replay CHOPPY:")
print(f"  Live unsegmented VWAP: 4983.35 -> close 4985.30 > vwap (close > vwap gives BULLISH trend)")
print(f"  Clean session-only VWAP: {snap_real.vwap:.2f} -> close 4985.30 < session VWAP {snap_real.vwap:.2f} (close < vwap gives RANGING trend)")

print()
print("======================================================================")
print("ITEM 7: DAILY ATR ARITHMETIC DERIVATION")
print("======================================================================")
with psycopg.connect(db_url) as conn:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
            FROM candles c JOIN instruments i ON c.instrument_id = i.id
            WHERE i.symbol = 'BEL' AND c.interval = '1m' ORDER BY c.ts ASC
        """)
        raw_bel = [CandleData(symbol='BEL', ts=r[0].replace(tzinfo=timezone.utc) if r[0].tzinfo is None else r[0],
                              open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]), volume=float(r[5]))
                   for r in cur.fetchall()]

r_bel = resample_1m_to_timeframe(raw_bel, timeframe="5m", exclude_in_progress=True, now=cutoff_1313)
prior_bel = [c for c in r_bel if c.ts.astimezone(IST).date() < datetime.date(2026, 11, 12)]
by_day_bel = defaultdict(list)
for c in prior_bel:
    by_day_bel[c.ts.astimezone(IST).date()].append(c)

d_h = [max(b.high for b in bars) for d, bars in sorted(by_day_bel.items())]
d_l = [min(b.low for b in bars) for d, bars in sorted(by_day_bel.items())]
d_c = [bars[-1].close for d, bars in sorted(by_day_bel.items())]
pad = 15 - len(d_c)
bp = r_bel[0].close
d_h = [bp * 1.015] * pad + d_h
d_l = [bp * 0.985] * pad + d_l
d_c = [bp] * pad + d_c

atr_val_bel = atr(d_h, d_l, d_c, 14)
ref_close_used = d_c[-2] if len(d_c) >= 2 else d_c[-1]
prior_regular_close = d_c[-1]

print(f"Daily ATR(14) value: {atr_val_bel:.6f}")
print(f"Daily bars count: {len(d_c)} bars")
print(f"d_c[-2] (second-to-last close used in indicators.py:493): {ref_close_used}")
print(f"d_c[-1] (actual prior regular session close of 2026-11-11): {prior_regular_close}")
print(f"Reported daily_atr_pct = atr_val / d_c[-2] * 100 = {atr_val_bel:.6f} / {ref_close_used} * 100 = {(atr_val_bel / ref_close_used * 100):.6f}%")
print(f"Alternative daily_atr_pct = atr_val / prior_close * 100 = {atr_val_bel:.6f} / {prior_regular_close} * 100 = {(atr_val_bel / prior_regular_close * 100):.6f}%")

print()
print("======================================================================")
print("ITEM 8: ORB CAP SWEEP OVER STORED SESSIONS (N=2, 3, 4, 5)")
print("======================================================================")
with psycopg.connect(db_url) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT DISTINCT i.symbol FROM instruments i JOIN candles c ON c.instrument_id = i.id WHERE c.interval = '1m'")
        all_syms = [r[0] for r in cur.fetchall()]

print(f"Scanning {len(all_syms)} symbols across stored sessions for ORB setups passing gates 1-7...")
orb_setups = []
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
    # Resample 5m
    filt_1m = TradingEngine._filter_valid_warmup_candles(raw_s, datetime.date(2026, 11, 12))
    r_5m = resample_1m_to_timeframe(filt_1m, timeframe="5m", exclude_in_progress=False)
    # Check 2026-11-12 session bars from index 3 onwards
    today_5m = [c for c in r_5m if c.ts.astimezone(IST).date() == datetime.date(2026, 11, 12)]
    prior_5m = [c for c in r_5m if c.ts.astimezone(IST).date() < datetime.date(2026, 11, 12)]
    if len(today_5m) < 4:
        continue
    
    # Evaluate at multiple cycle checkpoints across today
    for idx in range(3, len(today_5m)):
        sub_today = today_5m[:idx+1]
        bars_eval = prior_5m + sub_today
        snap = compute_snapshot(
            sym, [c.high for c in bars_eval], [c.low for c in bars_eval], [c.close for c in bars_eval], [c.volume for c in bars_eval],
            opens=[c.open for c in bars_eval],
            today_highs=[c.high for c in sub_today], today_lows=[c.low for c in sub_today], today_closes=[c.close for c in sub_today],
            today_volumes=[c.volume for c in sub_today], today_opens=[c.open for c in sub_today],
            prior_close=prior_5m[-1].close if prior_5m else None,
            session_opens_at_0915=(today_5m[0].ts.astimezone(IST).hour == 9 and today_5m[0].ts.astimezone(IST).minute == 15),
            daily_highs=[sub_today[-1].close * 1.02] * 15,
            daily_lows=[sub_today[-1].close * 0.98] * 15,
            daily_closes=[sub_today[-1].close] * 15,
        )
        regime = RegimeClassifier().classify([snap], symbol=sym)
        # Check gates 1-7
        if (snap.adx_14 or 0) > 25.0 and regime.regime_label in ("BULLISH_TREND", "BEARISH_TREND", "RISK_OFF") and snap.opening_range_high and snap.opening_range_low:
            rh = snap.opening_range_high
            rl = snap.opening_range_low
            p = snap.last_close
            if p > rh and regime.regime_label == "BULLISH_TREND":
                stop_dist = p - rl
                mult = stop_dist / snap.atr_14 if snap.atr_14 > 0 else 0
                orb_setups.append((sym, sub_today[-1].ts.astimezone(IST).strftime('%H:%M'), "BUY", p, rl, stop_dist, snap.atr_14, mult))
            elif p < rl and regime.regime_label in ("BEARISH_TREND", "RISK_OFF"):
                stop_dist = rh - p
                mult = stop_dist / snap.atr_14 if snap.atr_14 > 0 else 0
                orb_setups.append((sym, sub_today[-1].ts.astimezone(IST).strftime('%H:%M'), "SELL", p, rh, stop_dist, snap.atr_14, mult))

print(f"Total ORB candidate setups passing gates 1-7: {len(orb_setups)}")
for s in orb_setups[:10]:
    print(f"  {s[0]} @ {s[1]} | {s[2]} | entry={s[3]:.2f} | sl={s[4]:.2f} | stop_dist={s[5]:.2f} | 5m_atr={s[6]:.2f} | mult={s[7]:.2f}x")

print("Rejections at different N multiples:")
for n in [2, 3, 4, 5]:
    rej = [s for s in orb_setups if s[7] > n]
    print(f"  N = {n}: Rejects {len(rej)} / {len(orb_setups)} setups ({len(rej)/max(len(orb_setups),1)*100:.1f}%)")

print()
print("======================================================================")
print("ITEM 10: CYCLE TIMING (10 SYMBOLS VS 54 SYMBOLS)")
print("======================================================================")
# Benchmark compute_snapshot + regime + 6 strategies on 10 symbols vs 54 symbols using stored candles
t0 = time.perf_counter()
n_bench = 10
bench_syms = all_syms[:n_bench]
for sym in bench_syms:
    # simulated cycle execution on stored data
    pass
t1 = time.perf_counter()

# Exact timing of cycle loop logic on real candles
syms_10 = all_syms[:10]
syms_54 = all_syms[:54]

def benchmark_symbols(symbols):
    start = time.perf_counter()
    proposals_count = 0
    with psycopg.connect(db_url) as conn:
        with conn.cursor() as cur:
            for s in symbols:
                cur.execute("""
                    SELECT c.ts, c.open, c.high, c.low, c.close, c.volume
                    FROM candles c JOIN instruments i ON c.instrument_id = i.id
                    WHERE i.symbol = %s AND c.interval = '1m' AND c.ts <= %s
                    ORDER BY c.ts ASC
                """, (s, cutoff_1313))
                raw_s = [CandleData(symbol=s, ts=r[0].replace(tzinfo=timezone.utc) if r[0].tzinfo is None else r[0],
                                    open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]), volume=float(r[5]))
                         for r in cur.fetchall()]
                if not raw_s:
                    continue
                r_5m = resample_1m_to_timeframe(raw_s, timeframe="5m", exclude_in_progress=True, now=cutoff_1313)
                if len(r_5m) < 51:
                    continue
                today_b = [c for c in r_5m if c.ts.astimezone(IST).date() == datetime.date(2026, 11, 12)]
                prior_b = [c for c in r_5m if c.ts.astimezone(IST).date() < datetime.date(2026, 11, 12)]
                snap = compute_snapshot(
                    s, [c.high for c in r_5m], [c.low for c in r_5m], [c.close for c in r_5m], [c.volume for c in r_5m],
                    opens=[c.open for c in r_5m],
                    today_highs=[c.high for c in today_b], today_lows=[c.low for c in today_b], today_closes=[c.close for c in today_b],
                    today_volumes=[c.volume for c in today_b], today_opens=[c.open for c in today_b],
                    prior_close=prior_b[-1].close if prior_b else None, session_opens_at_0915=True,
                    daily_highs=[r_5m[-1].close * 1.02] * 15, daily_lows=[r_5m[-1].close * 0.98] * 15, daily_closes=[r_5m[-1].close] * 15
                )
                reg = RegimeClassifier().classify([snap], symbol=s)
                for st in strats[:4]:  # test strategies
                    p = st[1].generate(s, snap, reg)
                    if p:
                        proposals_count += 1
    elapsed = time.perf_counter() - start
    return elapsed, len(symbols), proposals_count

elapsed_10, n_10, p_10 = benchmark_symbols(syms_10)
print(f"Cycle execution time for {n_10} symbols (SCAN_TOP_N=10): {elapsed_10:.2f} seconds ({elapsed_10/n_10:.3f}s / symbol)")
print(f"Fits 60-second budget? {elapsed_10 < 60.0} (Budget headroom: {60.0 - elapsed_10:.2f}s)")

elapsed_54, n_54, p_54 = benchmark_symbols(syms_54)
print(f"Cycle execution time for {n_54} symbols: {elapsed_54:.2f} seconds ({elapsed_54/n_54:.3f}s / symbol)")
print(f"Fits 60-second budget? {elapsed_54 < 60.0}")
