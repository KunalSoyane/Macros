"""
scripts/run_phase4i_part4_walkforward.py — Phase 4i Part 4 (Items 10-12 + Sample-Size Amendment).

Runs on macros_test + Redis db=1 ONLY (audit_guard enforced).
- Loads all 141 clean regular NSE sessions (2026-05-04..2026-11-25, excluding 2026-11-08 Muhurat and 2026-11-26 partial).
- Chronological 60% IS (84 sessions) / 40% OOS (57 sessions) walk-forward split; parameters frozen from config.
- Item 10: OOS-only per-strategy & overall metrics, fees (R), maxDD, 1000-resample 95% bootstrap CI.
- Item 11: 1000-shuffle random-entry permutation baseline (matching time-of-day, side mix, SL/TP % dist),
           do-nothing benchmark, and OOS breakdowns by regime, time-of-day, and ATR tertiles.
- Item 12: OOS stop-design comparison with fees (baseline 0.40% floor vs ATR k=1.5, 2.0, 3.0 vs 0.60% floor / min-notional)
           with variant count and Bonferroni multiple-testing caveat (report-only).
- Sample-size amendment: N required to detect +0.10R at 95% CI / 80% power from measured OOS std.
"""
from __future__ import annotations

import math
import os
import random
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test")
os.environ.setdefault("REDIS_URL", "redis://redis:6379/1")
os.environ.setdefault("REDIS_DB", "1")
os.environ.setdefault("MACROS_ENV", "paper")
os.environ.setdefault("LIVE_TRADING_ARMED", "false")
os.environ.setdefault("LIVE_PHASE_L_CONFIRMED", "false")

from sqlalchemy import text
from core.data.audit_guard import enforce_test_environment
from core.data.db import get_db_session
from core.data.resampler import resample_1m_to_timeframe
from core.data.validator import CandleData
from core.analysis.indicators import compute_snapshot
from core.analysis.regime import RegimeClassifier
from core.analysis.screener import check_fee_viability
from core.strategies.momentum import MomentumStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.vwap_pullback import VWAPPullbackStrategy
from core.strategies.donchian_breakout import DonchianBreakoutStrategy
from core.strategies.squeeze_breakout import SqueezeBreakoutStrategy
from core.engine import DEFAULT_ACTIVE_INSTRUMENTS
from exec.fees import calculate_round_trip_fees
from scripts.run_phase4i_replay import (
    IST,
    SLIPPAGE_PCT,
    ReplayRiskGuard,
    build_daily_ohlc,
    check_bar_exit,
    sync_core_settings,
)

EQUITY_SYMBOLS = sorted({
    d["symbol"]
    for d in DEFAULT_ACTIVE_INSTRUMENTS
    if isinstance(d, dict) and "symbol" in d and str(d.get("segment", "EQUITY")).upper() == "EQUITY"
})

STARTING_EQUITY = 25000.0
DAILY_LOSS_LIMIT = 2500.0
EQUITY_FLOOR = 20000.0


def get_clean_session_dates_sql() -> list[str]:
    sql = text("""
        SELECT
            DATE(c.ts AT TIME ZONE 'Asia/Kolkata') AS dt,
            i.symbol,
            COUNT(*) AS bar_count,
            MIN(TO_CHAR(c.ts AT TIME ZONE 'Asia/Kolkata', 'HH24:MI')) AS first_bar
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m'
          AND i.is_active = true
          AND i.segment = 'EQUITY'
        GROUP BY dt, i.symbol
        ORDER BY dt ASC, i.symbol ASC
    """)
    by_date: dict[str, dict[str, tuple[int, str]]] = defaultdict(dict)
    with get_db_session() as session:
        rows = session.execute(sql).fetchall()
    for dt, sym, cnt, first_b in rows:
        if sym in EQUITY_SYMBOLS:
            by_date[str(dt)][sym] = (int(cnt), str(first_b))

    clean: list[str] = []
    for d_str in sorted(by_date.keys()):
        sym_map = by_date[d_str]
        if len(sym_map) < len(EQUITY_SYMBOLS):
            continue
        min_bars = min(v[0] for v in sym_map.values())
        firsts = {v[1] for v in sym_map.values()}
        if min_bars >= 350 and firsts == {"09:15"}:
            clean.append(d_str)
    return clean


def load_oos_1m_candles(start_date_str: str) -> dict[str, list[CandleData]]:
    sql = text("""
        SELECT i.symbol, c.ts, c.open, c.high, c.low, c.close, c.volume
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m'
          AND DATE(c.ts AT TIME ZONE 'Asia/Kolkata') >= :start_dt
          AND i.is_active = true
          AND i.segment = 'EQUITY'
        ORDER BY i.symbol, c.ts ASC
    """)
    by_sym: dict[str, list[CandleData]] = defaultdict(list)
    with get_db_session() as session:
        rows = session.execute(sql, {"start_dt": start_date_str}).fetchall()
    for sym, ts, o, h, l, c, v in rows:
        if sym in EQUITY_SYMBOLS:
            by_sym[sym].append(
                CandleData(symbol=sym, ts=ts, open=float(o), high=float(h), low=float(l), close=float(c), volume=float(v), interval="1m")
            )
    return dict(by_sym)


def bootstrap_ci_mean(values: list[float], n_boot: int = 2000, seed: int = 42) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    if len(values) == 1:
        return values[0], values[0]
    rng = random.Random(seed)
    n = len(values)
    means: list[float] = []
    for _ in range(n_boot):
        sample = [values[rng.randrange(n)] for _ in range(n)]
        means.append(sum(sample) / n)
    means.sort()
    lo = means[int(0.025 * n_boot)]
    hi = means[int(0.975 * n_boot)]
    return lo, hi


def _apply_stop_variant(
    side: str,
    fill_px: float,
    orig_sl: float,
    orig_tp: float,
    orig_entry: float,
    atr: float,
    variant: str,
) -> tuple[float, float, int | None] | None:
    """
    Return (sl, tp, override_qty_or_None) for a stop-design variant.
    Variants:
      - baseline_0.40pct: use proposal's SL/TP as-is (which enforces 0.40% floor)
      - atr_1.5x / atr_2.0x / atr_3.0x: stop = k * ATR, TP scaled by original R:R ratio
      - floor_0.60pct: enforce >= 0.60% stop distance, TP scaled by original R:R ratio
    """
    side_u = side.upper()
    orig_sl_dist = max(0.05, abs(orig_entry - orig_sl))
    orig_tp_dist = max(0.05, abs(orig_tp - orig_entry))
    rr = orig_tp_dist / orig_sl_dist

    if variant == "baseline_0.40pct":
        sl_dist = orig_sl_dist
    elif variant.startswith("atr_"):
        k = float(variant.split("_")[1].rstrip("x"))
        if atr <= 0:
            return None
        sl_dist = max(0.05, round(k * atr, 2))
    elif variant == "floor_0.60pct":
        sl_dist = max(orig_sl_dist, round(fill_px * 0.006, 2))
    else:
        raise ValueError(f"Unknown variant: {variant}")

    tp_dist = max(0.05, round(sl_dist * rr, 2))
    if side_u == "BUY":
        sl = round(fill_px - sl_dist, 2)
        tp = round(fill_px + tp_dist, 2)
    else:
        sl = round(fill_px + sl_dist, 2)
        tp = round(fill_px - tp_dist, 2)

    # Recompute qty for modified stop distance using 2% risk and 5x leverage cap
    if variant == "baseline_0.40pct":
        return sl, tp, None
    risk_budget = STARTING_EQUITY * 0.02
    qty_risk = int(risk_budget / sl_dist)
    qty_lev = int((STARTING_EQUITY * 5.0) / fill_px)
    qty = max(1, min(qty_risk, qty_lev))
    return sl, tp, qty


def precompute_session_data(
    date_str: str,
    all_candles: dict[str, list[CandleData]],
) -> dict[str, Any]:
    """Precompute 5m bars, 1m buckets, and (snap, reg) per (cur_t, sym) once per OOS session."""
    d_obj = datetime.strptime(date_str, "%Y-%m-%d").date()
    warmup_start = datetime(d_obj.year, d_obj.month, d_obj.day, 0, 0, tzinfo=IST) - timedelta(days=25)
    session_end = datetime(d_obj.year, d_obj.month, d_obj.day, 23, 59, tzinfo=IST)

    candles_by_sym: dict[str, list[CandleData]] = {}
    bars_5m_by_sym: dict[str, list[CandleData]] = {}
    bars_1m_today_by_5m: dict[str, dict[datetime, list[CandleData]]] = defaultdict(lambda: defaultdict(list))

    for sym, c_list in all_candles.items():
        sub = [c for c in c_list if warmup_start <= c.ts <= session_end]
        if not sub:
            continue
        candles_by_sym[sym] = sub
        bars_5m_by_sym[sym] = resample_1m_to_timeframe(sub, timeframe="5m", exclude_in_progress=False)
        for c in sub:
            c_ist = c.ts.astimezone(IST)
            if c_ist.date() == d_obj:
                bucket_min = (c_ist.minute // 5) * 5
                b_ts = c_ist.replace(minute=bucket_min, second=0, microsecond=0)
                bars_1m_today_by_5m[sym][b_ts].append(c)

    daily_ohlc = build_daily_ohlc(candles_by_sym, date_str)
    clf = RegimeClassifier()

    start_dt = datetime.strptime(f"{date_str} 09:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    end_dt = datetime.strptime(f"{date_str} 15:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)

    snaps_by_t: dict[datetime, list[tuple[str, Any, str]]] = defaultdict(list)
    # Advance index pointer per symbol in O(1) amortized
    sym_idx: dict[str, int] = {sym: 0 for sym in EQUITY_SYMBOLS}
    cur_t = start_dt
    while cur_t <= end_dt:
        for sym in EQUITY_SYMBOLS:
            all_5m = bars_5m_by_sym.get(sym, [])
            idx = sym_idx[sym]
            while idx < len(all_5m) and all_5m[idx].ts < cur_t:
                idx += 1
            sym_idx[sym] = idx
            if idx < 51:
                continue
            bars_5m = all_5m[max(0, idx - 400):idx]
            try:
                dh, dl, dc = daily_ohlc.get(sym, ([], [], []))
                snap = compute_snapshot(
                    sym,
                    highs=[b.high for b in bars_5m],
                    lows=[b.low for b in bars_5m],
                    closes=[b.close for b in bars_5m],
                    volumes=[b.volume for b in bars_5m],
                    opens=[b.open for b in bars_5m],
                    daily_highs=dh,
                    daily_lows=dl,
                    daily_closes=dc,
                )
                reg = clf.classify([snap], symbol=sym)
                snaps_by_t[cur_t].append((sym, snap, reg))
            except Exception:
                continue
        cur_t += timedelta(minutes=5)

    return {
        "date": date_str,
        "d_obj": d_obj,
        "candles_by_sym": candles_by_sym,
        "bars_1m_today_by_5m": bars_1m_today_by_5m,
        "snaps_by_t": snaps_by_t,
    }


def run_fast_session(
    sess_data: dict[str, Any],
    stop_variant: str = "baseline_0.40pct",
) -> dict[str, Any]:
    date_str = sess_data["date"]
    d_obj = sess_data["d_obj"]
    candles_by_sym = sess_data["candles_by_sym"]
    bars_1m_today_by_5m = sess_data["bars_1m_today_by_5m"]
    snaps_by_t = sess_data["snaps_by_t"]

    guard = ReplayRiskGuard(equity=STARTING_EQUITY, daily_loss_limit=DAILY_LOSS_LIMIT, equity_floor=EQUITY_FLOOR)

    strategies = [
        MomentumStrategy(equity=STARTING_EQUITY),
        MeanReversionStrategy(equity=STARTING_EQUITY),
        VWAPPullbackStrategy(equity=STARTING_EQUITY),
        DonchianBreakoutStrategy(equity=STARTING_EQUITY),
        SqueezeBreakoutStrategy(equity=STARTING_EQUITY),
    ]

    import config as _cfg_mod
    try:
        object.__setattr__(_cfg_mod.settings, "MOMENTUM_BUY_REGIME_GATE", False)
    except Exception:
        pass

    closed_trades: list[dict[str, Any]] = []
    equity_curve = [STARTING_EQUITY]
    mtm_equity_curve = [STARTING_EQUITY]

    start_dt = datetime.strptime(f"{date_str} 09:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    end_dt = datetime.strptime(f"{date_str} 15:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    sq_dt = datetime.strptime(f"{date_str} 15:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)

    def _record_mtm(bar_start: datetime) -> None:
        unr = 0.0
        for s_open, pos in guard.open_positions.items():
            b_list = bars_1m_today_by_5m[s_open].get(bar_start)
            if b_list:
                mark = float(b_list[-1].close)
                unr += (mark - pos["entry"]) * pos["qty"] if pos["side"] == "BUY" else (pos["entry"] - mark) * pos["qty"]
        mtm_equity_curve.append(guard.cur_equity + unr)

    def _close_pos(sym: str, pos: dict[str, Any], exit_px: float, exit_ts: datetime, reason: str) -> None:
        qty = pos["qty"]
        entry_px = pos["entry"]
        side = pos["side"]
        gross = (exit_px - entry_px) * qty if side == "BUY" else (entry_px - exit_px) * qty
        fees = calculate_round_trip_fees(entry_px * qty, exit_px * qty, side, product="equity_intraday", segment="EQUITY").total_fee
        net = gross - fees
        risk_1r = max(0.01, abs(entry_px - pos["sl"]) * qty)
        net_r = net / risk_1r
        fee_r = fees / risk_1r
        tr = {
            "date": date_str,
            "symbol": sym,
            "strategy": pos["strategy"],
            "side": side,
            "qty": qty,
            "entry_bar_ts": pos["entry_bar_ts"],
            "entry_px": entry_px,
            "sl": pos["sl"],
            "tp": pos["tp"],
            "exit_bar_ts": exit_ts,
            "exit_px": exit_px,
            "reason": reason,
            "gross": round(gross, 2),
            "fees": round(fees, 2),
            "net": round(net, 2),
            "risk_1r": round(risk_1r, 2),
            "net_R": round(net_r, 4),
            "fee_R": round(fee_r, 4),
            "regime": pos["regime"],
            "atr_pct": pos["atr_pct"],
            "stop_pct": pos["stop_pct"],
            "tp_pct": pos["tp_pct"],
        }
        guard.record_exit(sym, tr["net"])
        equity_curve.append(guard.cur_equity)
        closed_trades.append(tr)
        for strat in strategies:
            strat.equity = guard.cur_equity
        if guard.daily_pnl <= -DAILY_LOSS_LIMIT or guard.cur_equity <= EQUITY_FLOOR:
            guard._frozen = True

    def _process_exits(bar_start: datetime) -> None:
        for sym in list(guard.open_positions.keys()):
            pos = guard.open_positions[sym]
            bars_now = bars_1m_today_by_5m[sym].get(bar_start, [])
            if not bars_now:
                continue
            bar_hi = max(c.high for c in bars_now)
            bar_lo = min(c.low for c in bars_now)
            hit = check_bar_exit(pos["side"], pos["sl"], pos["tp"], bar_lo, bar_hi)
            if hit is not None:
                reason, exit_px = hit
                _close_pos(sym, pos, exit_px, bar_start, reason)
        _record_mtm(bar_start)

    cur_t = start_dt
    while cur_t <= end_dt:
        cycle_proposals = []
        for sym, snap, reg in snaps_by_t.get(cur_t, []):
            viab = check_fee_viability(
                price=snap.last_close,
                atr=snap.atr_14,
                equity=guard.cur_equity,
                max_cost_r=0.25,
                product="equity_intraday",
            )
            if not viab.viable:
                continue
            for strat in strategies:
                strat.equity = guard.cur_equity
                prop = strat.generate(sym, snap, reg)
                if prop is not None:
                    cycle_proposals.append((prop, viab.size_result.qty, snap, reg.regime_label))

        cycle_proposals.sort(key=lambda x: x[0].confidence, reverse=True)
        for prop, qty, snap, reg_val in cycle_proposals[:2]:
            sym = prop.symbol
            next_bars = bars_1m_today_by_5m[sym].get(cur_t, [])
            if not next_bars:
                continue
            next_open = float(next_bars[0].open)
            side_u = prop.side.upper()

            if stop_variant == "baseline_0.40pct":
                ent_p, sl_p, tp_p, q_p = prop.entry_price, prop.sl, prop.tp, qty
            else:
                v_res = _apply_stop_variant(side_u, prop.entry_price, prop.sl, prop.tp, prop.entry_price, snap.atr_14, stop_variant)
                if v_res is None:
                    continue
                sl_p, tp_p, q_ovr = v_res
                ent_p = prop.entry_price
                q_p = q_ovr if q_ovr is not None else qty

            approved = guard.try_entry(
                sym=sym, strategy=prop.strategy, side=prop.side,
                qty=q_p, price=ent_p, sl=sl_p, tp=tp_p, cur_t=cur_t,
            )
            if not approved or guard.last_signed_order is None:
                continue

            fill_px, sl, tp, approved_qty = guard.execute_paper_fill(guard.last_signed_order, next_open)
            pos = {
                "strategy": prop.strategy,
                "side": side_u,
                "qty": approved_qty,
                "signal_ts": cur_t,
                "entry_bar_ts": cur_t,
                "entry": fill_px,
                "sl": sl,
                "tp": tp,
                "regime": reg_val,
                "atr_pct": round(snap.atr_14 / max(0.01, fill_px), 6),
                "stop_pct": round(abs(fill_px - sl) / max(0.01, fill_px), 6),
                "tp_pct": round(abs(tp - fill_px) / max(0.01, fill_px), 6),
            }
            guard.record_fill(sym, pos)

            bar_hi = max(c.high for c in next_bars)
            bar_lo = min(c.low for c in next_bars)
            hit = check_bar_exit(side_u, sl, tp, bar_lo, bar_hi)
            if hit is not None:
                reason, exit_px = hit
                _close_pos(sym, guard.open_positions[sym], exit_px, cur_t, reason)

        if cur_t > start_dt:
            _process_exits(cur_t)
        cur_t += timedelta(minutes=5)

    bar_t = end_dt + timedelta(minutes=5)
    while bar_t < sq_dt:
        _process_exits(bar_t)
        bar_t += timedelta(minutes=5)

    for sym in list(guard.open_positions.keys()):
        pos = guard.open_positions[sym]
        bars_sq = bars_1m_today_by_5m[sym].get(sq_dt, [])
        if bars_sq:
            sq_open = float(bars_sq[0].open)
        else:
            day_bars = [c for c in candles_by_sym.get(sym, []) if c.ts.astimezone(IST).date() == d_obj and c.ts <= sq_dt]
            sq_open = float(day_bars[-1].close) if day_bars else pos["entry"]
        exit_px = round(sq_open * (1.0 - SLIPPAGE_PCT if pos["side"] == "BUY" else 1.0 + SLIPPAGE_PCT), 2)
        _close_pos(sym, pos, exit_px, sq_dt, "SQUAREOFF_1520")

    def _max_dd(curve: list[float]) -> float:
        pk = curve[0]
        mdd = 0.0
        for v in curve:
            if v > pk:
                pk = v
            dd = (pk - v) / pk if pk > 0 else 0.0
            if dd > mdd:
                mdd = dd
        return mdd

    return {
        "date": date_str,
        "trades": closed_trades,
        "max_dd_mtm": _max_dd(mtm_equity_curve),
        "max_dd_real": _max_dd(equity_curve),
    }


def summarize_oos(trades: list[dict[str, Any]], max_dd_mtm: float) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {"N": 0, "WR": 0.0, "exp_R": 0.0, "std_R": 0.0, "ci": (0.0, 0.0), "ci_excludes_0": False, "PF": 0.0, "fee_R": 0.0, "gross": 0.0, "fees": 0.0, "net": 0.0, "max_dd": max_dd_mtm * 100.0}
    rs = [t["net_R"] for t in trades]
    fee_rs = [t["fee_R"] for t in trades]
    wins = sum(1 for r in rs if r > 0)
    exp = sum(rs) / n
    var = sum((r - exp) ** 2 for r in rs) / max(1, n - 1)
    std = math.sqrt(var)
    ci = bootstrap_ci_mean(rs, n_boot=2000, seed=42)
    gross = sum(t["gross"] for t in trades)
    fees = sum(t["fees"] for t in trades)
    net = sum(t["net"] for t in trades)
    gp = sum(t["net"] for t in trades if t["net"] > 0)
    gl = abs(sum(t["net"] for t in trades if t["net"] < 0))
    pf = gp / gl if gl > 0 else (99.99 if gp > 0 else 0.0)
    return {
        "N": n,
        "wins": wins,
        "WR": wins / n * 100.0,
        "exp_R": exp,
        "std_R": std,
        "ci": ci,
        "ci_excludes_0": (ci[0] > 0 or ci[1] < 0),
        "PF": pf,
        "fee_R": sum(fee_rs) / n,
        "gross": gross,
        "fees": fees,
        "net": net,
        "max_dd": max_dd_mtm * 100.0,
    }


def run_permutation_baseline(
    oos_trades: list[dict[str, Any]],
    all_candles: dict[str, list[CandleData]],
    n_shuffles: int = 1000,
    seed: int = 42,
) -> dict[str, Any]:
    """
    1000-shuffle random-entry baseline matching OOS time-of-day, side mix, stop% and tp% distribution.
    Precomputes simulated net_R for every (date, entry_bar_ts, side, stop_pct, tp_pct, qty) across all 54 symbols,
    then samples N_oos random symbol outcomes 1000 times.
    """
    if not oos_trades:
        return {"n_shuffles": n_shuffles, "obs_exp_R": 0.0, "perm_mean_R": 0.0, "p_value": 1.0}

    # Index 1m bars by (date_str, symbol) for fast lookup
    day_sym_bars: dict[tuple[str, str], list[CandleData]] = defaultdict(list)
    oos_dates = {t["date"] for t in oos_trades}
    for sym, c_list in all_candles.items():
        for c in c_list:
            d_str = c.ts.astimezone(IST).strftime("%Y-%m-%d")
            if d_str in oos_dates:
                day_sym_bars[(d_str, sym)].append(c)

    # For each OOS trade slot, precompute net_R across all 54 symbols at that exact timestamp & side & stop/tp%
    slot_outcomes: list[list[float]] = []
    for t in oos_trades:
        d_str = t["date"]
        ent_ts = t["entry_bar_ts"]
        side = t["side"]
        stop_pct = t["stop_pct"]
        tp_pct = t["tp_pct"]
        sq_dt = datetime.strptime(f"{d_str} 15:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)

        outcomes_for_slot: list[float] = []
        for sym in EQUITY_SYMBOLS:
            bars = day_sym_bars.get((d_str, sym), [])
            rem = [b for b in bars if ent_ts <= b.ts <= sq_dt]
            if not rem:
                continue
            next_open = float(rem[0].open)
            fill_px = round(next_open * (1.0 + SLIPPAGE_PCT if side == "BUY" else 1.0 - SLIPPAGE_PCT), 2)
            sl_dist = max(0.05, round(fill_px * stop_pct, 2))
            tp_dist = max(0.05, round(fill_px * tp_pct, 2))
            sl = round(fill_px - sl_dist, 2) if side == "BUY" else round(fill_px + sl_dist, 2)
            tp = round(fill_px + tp_dist, 2) if side == "BUY" else round(fill_px - tp_dist, 2)
            qty = max(1, min(int((STARTING_EQUITY * 0.02) / sl_dist), int((STARTING_EQUITY * 5.0) / fill_px)))

            exit_px = None
            for b in rem:
                if b.ts >= sq_dt:
                    exit_px = round(float(b.open) * (1.0 - SLIPPAGE_PCT if side == "BUY" else 1.0 + SLIPPAGE_PCT), 2)
                    break
                hit = check_bar_exit(side, sl, tp, b.low, b.high)
                if hit is not None:
                    _, exit_px = hit
                    break
            if exit_px is None:
                exit_px = round(float(rem[-1].close) * (1.0 - SLIPPAGE_PCT if side == "BUY" else 1.0 + SLIPPAGE_PCT), 2)
            gross = (exit_px - fill_px) * qty if side == "BUY" else (fill_px - exit_px) * qty
            fees = calculate_round_trip_fees(fill_px * qty, exit_px * qty, side, product="equity_intraday", segment="EQUITY").total_fee
            net_r = (gross - fees) / max(0.01, abs(fill_px - sl) * qty)
            outcomes_for_slot.append(net_r)
        slot_outcomes.append(outcomes_for_slot)

    rng = random.Random(seed)
    shuffle_means: list[float] = []
    for _ in range(n_shuffles):
        vals = [slot[rng.randrange(len(slot))] for slot in slot_outcomes if slot]
        shuffle_means.append(sum(vals) / len(vals))

    obs_exp = sum(t["net_R"] for t in oos_trades) / len(oos_trades)
    p_ge = sum(1 for m in shuffle_means if m >= obs_exp) / n_shuffles
    perm_mean = sum(shuffle_means) / n_shuffles
    shuffle_means.sort()
    return {
        "n_shuffles": n_shuffles,
        "obs_exp_R": obs_exp,
        "perm_mean_R": perm_mean,
        "perm_p5": shuffle_means[int(0.05 * n_shuffles)],
        "perm_p95": shuffle_means[int(0.95 * n_shuffles)],
        "p_value": p_ge,
    }


def main() -> None:
    t_start = time.time()
    enforce_test_environment()
    cfg = sync_core_settings()
    print("=" * 78)
    print("Phase 4i Part 4 — Walk-Forward OOS (Item 10), Baselines (Item 11), Stop Design (Item 12)")
    print(f"Core settings synced: {cfg}")
    print("=" * 78)

    clean_dates = get_clean_session_dates_sql()
    split_idx = int(len(clean_dates) * 0.60)
    is_dates = clean_dates[:split_idx]
    oos_dates = clean_dates[split_idx:]
    print(f"Clean regular sessions: {len(clean_dates)} ({clean_dates[0]} to {clean_dates[-1]})", flush=True)
    print(f"Walk-forward split (60/40): IS={len(is_dates)} ({is_dates[0]}..{is_dates[-1]}) | OOS={len(oos_dates)} ({oos_dates[0]}..{oos_dates[-1]})", flush=True)

    warmup_load_dt = (datetime.strptime(oos_dates[0], "%Y-%m-%d") - timedelta(days=28)).strftime("%Y-%m-%d")
    all_candles = load_oos_1m_candles(warmup_load_dt)
    print(f"Loaded OOS 1m candles from {warmup_load_dt}: {sum(len(v) for v in all_candles.values())} rows", flush=True)

    # Precompute snapshots once across all 57 OOS sessions
    t_pre = time.time()
    precomputed_oos = []
    for i_d, d in enumerate(oos_dates, 1):
        precomputed_oos.append(precompute_session_data(d, all_candles))
        if i_d % 10 == 0 or i_d == len(oos_dates):
            print(f"  Precomputed {i_d}/{len(oos_dates)} OOS sessions ({time.time() - t_pre:.1f}s)", flush=True)

    # ITEM 10: Run OOS ONLY with frozen config
    oos_trades: list[dict[str, Any]] = []
    oos_worst_dd = 0.0
    for sess_data in precomputed_oos:
        res = run_fast_session(sess_data, stop_variant="baseline_0.40pct")
        oos_trades.extend(res["trades"])
        oos_worst_dd = max(oos_worst_dd, res["max_dd_mtm"])

    overall = summarize_oos(oos_trades, oos_worst_dd)
    print("\n=== ITEM 10: OOS RESULTS (FROZEN CONFIG, 25k PROFILE) ===")
    print(
        f"OVERALL OOS ({len(oos_dates)} sessions): N={overall['N']} WR={overall['WR']:.1f}% ({overall.get('wins',0)}/{overall['N']}) "
        f"Exp={overall['exp_R']:+.3f}R std={overall['std_R']:.3f}R 95%CI=[{overall['ci'][0]:+.3f}R, {overall['ci'][1]:+.3f}R] "
        f"CI_excl_0={overall['ci_excludes_0']} PF={overall['PF']:.2f} fee_R={overall['fee_R']:.3f}R "
        f"Gross={overall['gross']:+.2f} Fees={overall['fees']:.2f} Net={overall['net']:+.2f} maxDD={overall['max_dd']:.2f}%"
    )

    by_strat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in oos_trades:
        by_strat[t["strategy"]].append(t)
    print("Per-Strategy OOS:")
    for sname in ["momentum", "vwap_pullback", "donchian_breakout", "mean_reversion", "squeeze_breakout"]:
        st = summarize_oos(by_strat.get(sname, []), oos_worst_dd)
        print(
            f"  {sname:<18} | N={st['N']:3d} | WR={st['WR']:5.1f}% | Exp={st['exp_R']:+.3f}R | "
            f"95%CI=[{st['ci'][0]:+.3f}R, {st['ci'][1]:+.3f}R] | CI_excl_0={str(st.get('ci_excludes_0', False)):5s} | "
            f"PF={st['PF']:5.2f} | fee_R={st['fee_R']:.3f}R | Net={st['net']:+8.2f}"
        )

    # ITEM 11: Baselines & OOS Breakdowns
    print("\n=== ITEM 11: BASELINES & OOS BREAKDOWNS ===")
    perm = run_permutation_baseline(oos_trades, all_candles, n_shuffles=1000, seed=42)
    print(
        f"Permutation Baseline (1000 shuffles, matched ToD/side/SL/TP): "
        f"perm_mean={perm['perm_mean_R']:+.3f}R [p5={perm['perm_p5']:+.3f}R, p95={perm['perm_p95']:+.3f}R] "
        f"vs obs={perm['obs_exp_R']:+.3f}R -> p_value={perm['p_value']:.4f}"
    )
    print("Do-Nothing Benchmark: N=0 | Exp=+0.000R | Fees=0.00 | Net=+0.00 | maxDD=0.00%")

    # Breakdown by regime
    print("OOS Breakdown by Regime:")
    by_reg: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in oos_trades:
        by_reg[t["regime"]].append(t)
    for r_k in sorted(by_reg):
        rs = summarize_oos(by_reg[r_k], 0.0)
        print(f"  {r_k:<16} | N={rs['N']:3d} | WR={rs['WR']:5.1f}% | Exp={rs['exp_R']:+.3f}R | 95%CI=[{rs['ci'][0]:+.3f}R, {rs['ci'][1]:+.3f}R] | Net={rs['net']:+8.2f}")

    # Breakdown by time-of-day
    print("OOS Breakdown by Time-of-Day (IST):")
    by_tod: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in oos_trades:
        hm = t["entry_bar_ts"].astimezone(IST).strftime("%H:%M")
        bucket = "09:20-11:00" if hm < "11:00" else ("11:00-13:30" if hm < "13:30" else "13:30-15:00")
        by_tod[bucket].append(t)
    for b_k in ["09:20-11:00", "11:00-13:30", "13:30-15:00"]:
        ts = summarize_oos(by_tod.get(b_k, []), 0.0)
        print(f"  {b_k:<16} | N={ts['N']:3d} | WR={ts['WR']:5.1f}% | Exp={ts['exp_R']:+.3f}R | 95%CI=[{ts['ci'][0]:+.3f}R, {ts['ci'][1]:+.3f}R] | Net={ts['net']:+8.2f}")

    # Breakdown by ATR tertiles
    print("OOS Breakdown by ATR% Tertiles:")
    if oos_trades:
        atrs = sorted(t["atr_pct"] for t in oos_trades)
        q1 = atrs[len(atrs) // 3]
        q2 = atrs[(2 * len(atrs)) // 3]
        by_atr: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for t in oos_trades:
            lbl = f"Low (<={q1*100:.2f}%)" if t["atr_pct"] <= q1 else (f"Mid (<={q2*100:.2f}%)" if t["atr_pct"] <= q2 else f"High (>{q2*100:.2f}%)")
            by_atr[lbl].append(t)
        for a_k in sorted(by_atr):
            asum = summarize_oos(by_atr[a_k], 0.0)
            print(f"  {a_k:<20} | N={asum['N']:3d} | WR={asum['WR']:5.1f}% | Exp={asum['exp_R']:+.3f}R | 95%CI=[{asum['ci'][0]:+.3f}R, {asum['ci'][1]:+.3f}R] | Net={asum['net']:+8.2f}")

    # ITEM 12: OOS Stop-Design Comparison (report-only)
    print("\n=== ITEM 12: OOS STOP-DESIGN COMPARISON (REPORT-ONLY, K=5 VARIANTS) ===")
    variants = ["baseline_0.40pct", "atr_1.5x", "atr_2.0x", "atr_3.0x", "floor_0.60pct"]
    for var in variants:
        v_trades: list[dict[str, Any]] = []
        v_dd = 0.0
        for sess_data in precomputed_oos:
            res = run_fast_session(sess_data, stop_variant=var)
            v_trades.extend(res["trades"])
            v_dd = max(v_dd, res["max_dd_mtm"])
        vs = summarize_oos(v_trades, v_dd)
        print(
            f"  {var:<18} | N={vs['N']:3d} | WR={vs['WR']:5.1f}% | Exp={vs['exp_R']:+.3f}R | "
            f"95%CI=[{vs['ci'][0]:+.3f}R, {vs['ci'][1]:+.3f}R] | PF={vs['PF']:5.2f} | "
            f"fee_R={vs['fee_R']:.3f}R | Net={vs['net']:+8.2f} | maxDD={vs['max_dd']:.2f}%"
        )
    print("  Multiple-testing caveat: K=5 variants tested on same OOS -> Bonferroni alpha=0.01 (|z|>=2.576).")

    # SAMPLE-SIZE AMENDMENT
    print("\n=== SAMPLE-SIZE AMENDMENT ===")
    std_r = overall["std_R"]
    n_ci = math.ceil((1.96 * std_r / 0.10) ** 2) if std_r > 0 else 0
    n_pow80 = math.ceil(((1.96 + 0.84) * std_r / 0.10) ** 2) if std_r > 0 else 0
    tps = overall["N"] / max(1, len(oos_dates))
    sess_ci = math.ceil(n_ci / tps) if tps > 0 else 0
    sess_pow = math.ceil(n_pow80 / tps) if tps > 0 else 0
    print(f"  Measured OOS std_R={std_r:.3f}R | trades/session={tps:.2f}")
    print(f"  Required N for +-0.10R 95% CI half-width: N={n_ci} trades (~{sess_ci} sessions)")
    print(f"  Required N for 80% power at alpha=0.05 (+0.10R): N={n_pow80} trades (~{sess_pow} sessions)")
    print(f"  141 clean sessions (~{int(141 * tps)} trades) sufficient? CI_reached={141 >= sess_ci}, Power80_reached={141 >= sess_pow}")
    print(f"\nCompleted in {time.time() - t_start:.1f}s")


if __name__ == "__main__":
    main()
