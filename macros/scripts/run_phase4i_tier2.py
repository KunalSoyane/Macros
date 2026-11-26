"""
scripts/run_phase4i_tier2.py — Phase 4i Items 10, 11, 12:
- Walk-forward test on backfilled history (Item 10)
- Baselines: 1,000 random-entry shuffles, do-nothing benchmark, breakdowns (Item 11)
- Stop design comparison: 0.40% floor vs ATR 1.5x/2x/3x vs minimum-notional (Item 12)
"""
from __future__ import annotations

import math
import os
import random
import sys
import time
from collections import defaultdict
from datetime import datetime, time as dt_time, timedelta, timezone
from typing import Any

import numpy as np
from sqlalchemy import create_engine, text

# Set environment
os.environ["DATABASE_URL"] = "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test"
os.environ["MACROS_ENV"] = "paper"
os.environ["LIVE_TRADING_ARMED"] = "false"
os.environ["LIVE_PHASE_L_CONFIRMED"] = "false"

from core.analysis.indicators import compute_snapshot
from core.analysis.regime import RegimeClassifier
from core.analysis.screener import check_fee_viability
from core.data.audit_guard import enforce_test_environment
from core.data.resampler import resample_1m_to_timeframe
from core.data.validator import CandleData
from core.strategies.donchian_breakout import DonchianBreakoutStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.momentum import MomentumStrategy
from core.strategies.sizing import compute_sl_tp
from core.strategies.squeeze_breakout import SqueezeBreakoutStrategy
from core.strategies.vwap_pullback import VWAPPullbackStrategy
from exec.fees import calculate_round_trip_fees

IST = timezone(timedelta(hours=5, minutes=30))
SLIPPAGE_PCT = 0.0005


def load_all_sessions(engine) -> list[str]:
    """Get all standard full sessions sorted chronologically."""
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT DATE(c.ts AT TIME ZONE 'Asia/Kolkata') AS s_date
            FROM candles c
            JOIN instruments i ON c.instrument_id = i.id
            WHERE c.interval = '1m' AND i.segment = 'EQUITY'
              AND i.symbol NOT LIKE 'IDEM%' AND i.symbol NOT LIKE 'SRC%' AND i.symbol NOT LIKE 'SW%' AND i.symbol NOT LIKE 'TZ%'
            GROUP BY s_date
            HAVING COUNT(*) >= 18000 AND MIN(c.ts AT TIME ZONE 'Asia/Kolkata')::time <= '09:16:00'
            ORDER BY s_date ASC;
        """)).fetchall()
    return [r[0].strftime("%Y-%m-%d") for r in rows]


def load_candles_for_session(engine, date_str: str, lookback_days: int = 10) -> dict[str, list[CandleData]]:
    start_dt = (datetime.strptime(date_str, "%Y-%m-%d") - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    sql = text("""
        SELECT i.symbol, c.ts, c.open, c.high, c.low, c.close, c.volume
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m'
          AND DATE(c.ts AT TIME ZONE 'Asia/Kolkata') >= :start_dt
          AND DATE(c.ts AT TIME ZONE 'Asia/Kolkata') <= :date_str
          AND i.is_active = true AND i.segment = 'EQUITY'
          AND i.symbol NOT LIKE 'IDEM%' AND i.symbol NOT LIKE 'SRC%' AND i.symbol NOT LIKE 'SW%' AND i.symbol NOT LIKE 'TZ%'
        ORDER BY i.symbol, c.ts ASC;
    """)
    by_sym = defaultdict(list)
    with engine.connect() as conn:
        rows = conn.execute(sql, {"start_dt": start_dt, "date_str": date_str}).fetchall()
    for sym, ts, o, h, l, c, v in rows:
        by_sym[sym].append(
            CandleData(symbol=sym, ts=ts, open=float(o), high=float(h), low=float(l), close=float(c), volume=float(v), interval="1m")
        )
    return dict(by_sym)


def prepare_signal_bars(candles_1m: list[CandleData], cur_t: datetime) -> list[CandleData]:
    c_slice = [c for c in candles_1m if c.ts < cur_t]
    return resample_1m_to_timeframe(c_slice, timeframe="5m", exclude_in_progress=True, now=cur_t)


def check_bar_exit(side: str, sl: float, tp: float, bar_lo: float, bar_hi: float) -> tuple[str, float] | None:
    side_u = side.upper()
    if side_u == "BUY":
        if bar_lo <= sl:
            return "SL", round(sl * (1.0 - SLIPPAGE_PCT), 2)
        if bar_hi >= tp:
            return "TP", round(tp * (1.0 - SLIPPAGE_PCT), 2)
    else:
        if bar_hi >= sl:
            return "SL", round(sl * (1.0 + SLIPPAGE_PCT), 2)
        if bar_lo <= tp:
            return "TP", round(tp * (1.0 + SLIPPAGE_PCT), 2)
    return None


def run_single_session(
    engine,
    date_str: str,
    equity: float = 25000.0,
    daily_loss_limit: float = 2500.0,
    equity_floor: float = 20000.0,
    stop_mode: str = "default",  # "default", "atr_1.5", "atr_2.0", "atr_3.0", "min_notional"
) -> list[dict[str, Any]]:
    candles_by_sym = load_candles_for_session(engine, date_str)
    if not candles_by_sym:
        return []

    strategies = [
        MomentumStrategy(equity=equity),
        MeanReversionStrategy(equity=equity),
        VWAPPullbackStrategy(equity=equity),
        DonchianBreakoutStrategy(equity=equity),
        SqueezeBreakoutStrategy(equity=equity),
    ]
    clf = RegimeClassifier()

    MAX_OPEN = 3
    MAX_DAILY = 6
    daily_trades = 0
    cur_equity = equity
    daily_pnl = 0.0
    open_positions = {}
    closed_trades = []
    frozen = False

    start_dt = datetime.strptime(f"{date_str} 09:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    end_dt = datetime.strptime(f"{date_str} 15:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    sq_dt = datetime.strptime(f"{date_str} 15:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)

    def _process_exits(bar_start: datetime):
        nonlocal cur_equity, daily_pnl, frozen
        bar_end = bar_start + timedelta(minutes=5)
        for sym in list(open_positions.keys()):
            pos = open_positions[sym]
            bars_now = [c for c in candles_by_sym.get(sym, []) if bar_start <= c.ts < bar_end]
            if not bars_now:
                continue
            bar_hi = max(c.high for c in bars_now)
            bar_lo = min(c.low for c in bars_now)
            hit = check_bar_exit(pos["side"], pos["sl"], pos["tp"], bar_lo, bar_hi)
            if hit is not None:
                reason, exit_px = hit
                qty = pos["qty"]
                side = pos["side"]
                entry_px = pos["entry"]
                gross = (exit_px - entry_px) * qty if side == "BUY" else (entry_px - exit_px) * qty
                fees = calculate_round_trip_fees(entry_px * qty, exit_px * qty, side, product="equity_intraday", segment="EQUITY").total_fee
                net = gross - fees
                risk_1r = max(0.01, abs(entry_px - pos["sl"]) * qty)
                net_r = net / risk_1r
                cur_equity += net
                daily_pnl += net
                closed_trades.append({
                    "symbol": sym, "strategy": pos["strategy"], "side": side, "qty": qty,
                    "signal_ts": pos["signal_ts"], "entry_bar_ts": pos["entry_bar_ts"],
                    "entry_px": entry_px, "sl": pos["sl"], "tp": pos["tp"],
                    "exit_bar_ts": bar_start, "exit_px": exit_px, "reason": reason,
                    "gross": round(gross, 2), "fees": round(fees, 2), "net": round(net, 2),
                    "risk_1r": round(risk_1r, 2), "net_R": round(net_r, 4),
                    "regime": pos["regime"], "atr": pos["atr"], "date": date_str,
                })
                del open_positions[sym]
                if daily_pnl <= -daily_loss_limit or cur_equity <= equity_floor:
                    frozen = True

    cur_t = start_dt
    while cur_t <= end_dt:
        if not frozen and daily_trades < MAX_DAILY and len(open_positions) < MAX_OPEN:
            cycle_props = []
            for sym, c_list in candles_by_sym.items():
                bars_5m = prepare_signal_bars(c_list, cur_t)
                if len(bars_5m) < 51:
                    continue
                try:
                    snap = compute_snapshot(
                        sym,
                        highs=[b.high for b in bars_5m], lows=[b.low for b in bars_5m],
                        closes=[b.close for b in bars_5m], volumes=[b.volume for b in bars_5m],
                        opens=[b.open for b in bars_5m],
                    )
                    reg = clf.classify([snap], symbol=sym)
                except Exception:
                    continue

                viab = check_fee_viability(price=snap.last_close, atr=snap.atr_14, equity=cur_equity, max_cost_r=0.25, product="equity_intraday")
                if not viab.viable:
                    continue

                for strat in strategies:
                    strat.equity = cur_equity
                    prop = strat.generate(sym, snap, reg)
                    if prop is not None:
                        cycle_props.append((prop, viab.size_result.qty, snap.atr_14, reg.regime_label))

            cycle_props.sort(key=lambda x: x[0].confidence, reverse=True)
            for prop, qty, atr, r_label in cycle_props[:2]:
                if prop.symbol in open_positions or len(open_positions) >= MAX_OPEN or daily_trades >= MAX_DAILY:
                    continue
                next_end = cur_t + timedelta(minutes=5)
                next_bars = [c for c in candles_by_sym.get(prop.symbol, []) if cur_t <= c.ts < next_end]
                if not next_bars:
                    continue
                next_open = float(next_bars[0].open)
                side_u = prop.side.upper()
                if side_u == "BUY":
                    fill_px = round(next_open * (1.0 + SLIPPAGE_PCT), 2)
                    # Stop design adjustment
                    if stop_mode == "atr_1.5":
                        sl = round(fill_px - 1.5 * atr, 2)
                        tp = round(fill_px + 3.0 * atr, 2)
                    elif stop_mode == "atr_2.0":
                        sl = round(fill_px - 2.0 * atr, 2)
                        tp = round(fill_px + 4.0 * atr, 2)
                    elif stop_mode == "atr_3.0":
                        sl = round(fill_px - 3.0 * atr, 2)
                        tp = round(fill_px + 6.0 * atr, 2)
                    elif stop_mode == "min_notional":
                        # Ensure stop distance >= 1% to prevent tight fee drag
                        sl_dist = max(0.01 * fill_px, prop.entry_price - prop.sl)
                        sl = round(fill_px - sl_dist, 2)
                        tp = round(fill_px + 2.0 * sl_dist, 2)
                    else:  # default engine
                        sl_dist = max(0.01, prop.entry_price - prop.sl)
                        tp_dist = max(0.01, prop.tp - prop.entry_price)
                        sl = round(fill_px - sl_dist, 2)
                        tp = round(fill_px + tp_dist, 2)
                else:
                    fill_px = round(next_open * (1.0 - SLIPPAGE_PCT), 2)
                    if stop_mode == "atr_1.5":
                        sl = round(fill_px + 1.5 * atr, 2)
                        tp = round(fill_px - 3.0 * atr, 2)
                    elif stop_mode == "atr_2.0":
                        sl = round(fill_px + 2.0 * atr, 2)
                        tp = round(fill_px - 4.0 * atr, 2)
                    elif stop_mode == "atr_3.0":
                        sl = round(fill_px + 3.0 * atr, 2)
                        tp = round(fill_px - 6.0 * atr, 2)
                    elif stop_mode == "min_notional":
                        sl_dist = max(0.01 * fill_px, prop.sl - prop.entry_price)
                        sl = round(fill_px + sl_dist, 2)
                        tp = round(fill_px - 2.0 * sl_dist, 2)
                    else:
                        sl_dist = max(0.01, prop.sl - prop.entry_price)
                        tp_dist = max(0.01, prop.entry_price - prop.tp)
                        sl = round(fill_px + sl_dist, 2)
                        tp = round(fill_px - tp_dist, 2)

                open_positions[prop.symbol] = {
                    "strategy": prop.strategy, "side": side_u, "qty": qty,
                    "signal_ts": cur_t, "entry_bar_ts": cur_t, "entry": fill_px,
                    "sl": sl, "tp": tp, "regime": r_label, "atr": atr,
                }
                daily_trades += 1

        _process_exits(cur_t)
        cur_t += timedelta(minutes=5)

    # Pre-squareoff monitoring 15:05..15:15
    while cur_t < sq_dt:
        _process_exits(cur_t)
        cur_t += timedelta(minutes=5)

    # 15:20 squareoff
    for sym, pos in list(open_positions.items()):
        c_day = [c for c in candles_by_sym.get(sym, []) if c.ts <= sq_dt]
        raw_px = float(c_day[-1].close) if c_day else pos["entry"]
        exit_px = round(raw_px * (1.0 - SLIPPAGE_PCT), 2) if pos["side"] == "BUY" else round(raw_px * (1.0 + SLIPPAGE_PCT), 2)
        qty = pos["qty"]
        side = pos["side"]
        entry_px = pos["entry"]
        gross = (exit_px - entry_px) * qty if side == "BUY" else (entry_px - exit_px) * qty
        fees = calculate_round_trip_fees(entry_px * qty, exit_px * qty, side, product="equity_intraday", segment="EQUITY").total_fee
        net = gross - fees
        risk_1r = max(0.01, abs(entry_px - pos["sl"]) * qty)
        net_r = net / risk_1r
        cur_equity += net
        daily_pnl += net
        closed_trades.append({
            "symbol": sym, "strategy": pos["strategy"], "side": side, "qty": qty,
            "signal_ts": pos["signal_ts"], "entry_bar_ts": pos["entry_bar_ts"],
            "entry_px": entry_px, "sl": pos["sl"], "tp": pos["tp"],
            "exit_bar_ts": sq_dt, "exit_px": exit_px, "reason": "squareoff",
            "gross": round(gross, 2), "fees": round(fees, 2), "net": round(net, 2),
            "risk_1r": round(risk_1r, 2), "net_R": round(net_r, 4),
            "regime": pos["regime"], "atr": pos["atr"], "date": date_str,
        })
        del open_positions[sym]

    return closed_trades


def run_random_entry_shuffles(
    trades: list[dict[str, Any]],
    candles_cache: dict[str, dict[str, list[CandleData]]],
    n_trials: int = 1000,
) -> tuple[float, list[float]]:
    """Item 11: 1,000 random-entry shuffles preserving session, side mix, and stop/target distance."""
    if not trades:
        return 1.0, []

    actual_exp = float(np.mean([t["net_R"] for t in trades]))
    shuffle_exp_list = []

    for trial in range(n_trials):
        trial_r = []
        for t in trades:
            d_str = t["date"]
            sym = t["symbol"]
            c_sym = candles_cache.get(d_str, {}).get(sym, [])
            # Bars between 09:20 and 14:30
            eligible_bars = [c for c in c_sym if dt_time(9, 20) <= c.ts.astimezone(IST).time() <= dt_time(14, 30)]
            if not eligible_bars:
                trial_r.append(0.0)
                continue
            rand_bar = random.choice(eligible_bars)
            entry_px = float(rand_bar.open)
            side = t["side"]
            sl_dist = abs(t["entry_px"] - t["sl"])
            tp_dist = abs(t["tp"] - t["entry_px"])
            sl = entry_px - sl_dist if side == "BUY" else entry_px + sl_dist
            tp = entry_px + tp_dist if side == "BUY" else entry_px - tp_dist

            # Forward scan for exit
            subsequent = [c for c in c_sym if c.ts > rand_bar.ts and c.ts.astimezone(IST).time() <= dt_time(15, 20)]
            exit_px = entry_px
            for c in subsequent:
                hit = check_bar_exit(side, sl, tp, float(c.low), float(c.high))
                if hit is not None:
                    _, exit_px = hit
                    break
            else:
                if subsequent:
                    exit_px = float(subsequent[-1].close)

            qty = t["qty"]
            gross = (exit_px - entry_px) * qty if side == "BUY" else (entry_px - exit_px) * qty
            fees = calculate_round_trip_fees(entry_px * qty, exit_px * qty, side, product="equity_intraday", segment="EQUITY").total_fee
            net = gross - fees
            risk_1r = max(0.01, sl_dist * qty)
            trial_r.append(net / risk_1r)

        shuffle_exp_list.append(float(np.mean(trial_r)))

    p_value = float(np.mean([s >= actual_exp for s in shuffle_exp_list]))
    return p_value, shuffle_exp_list


def main() -> None:
    test_db_url = "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test"
    redis_pw = os.environ.get("REDIS_PASSWORD", "")
    test_redis_url = f"redis://:{redis_pw}@redis:6379/1"
    enforce_test_environment(custom_db_url=test_db_url, custom_redis_url=test_redis_url)
    engine = create_engine(test_db_url)

    all_sessions = load_all_sessions(engine)
    print(f"Total standard sessions loaded from test DB: {len(all_sessions)}")

    # 70% In-Sample (Calibration / Warmup), 30% Out-of-Sample
    split_idx = int(len(all_sessions) * 0.70)
    insample_sessions = all_sessions[:split_idx]
    oos_sessions = all_sessions[split_idx:]

    print(f"In-sample sessions: {len(insample_sessions)} ({insample_sessions[0]} to {insample_sessions[-1]})")
    print(f"Out-of-sample sessions: {len(oos_sessions)} ({oos_sessions[0]} to {oos_sessions[-1]})")

    # =========================================================================
    # ITEM 10: WALK-FORWARD TEST (Out-of-Sample Only)
    # =========================================================================
    print("\n" + "=" * 70)
    print("ITEM 10: OUT-OF-SAMPLE WALK-FORWARD PERFORMANCE REPORT")
    print("=" * 70)

    oos_trades = []
    candles_cache = {}
    for dt in oos_sessions:
        trades = run_single_session(engine, dt, equity=25000.0, daily_loss_limit=2500.0, equity_floor=20000.0, stop_mode="default")
        oos_trades.extend(trades)
        candles_cache[dt] = load_candles_for_session(engine, dt, lookback_days=1)

    n = len(oos_trades)
    print(f"Total Out-of-Sample Trades: {n}")
    if n > 0:
        r_vals = np.array([t["net_R"] for t in oos_trades])
        wins = [t for t in oos_trades if t["net"] > 0]
        losses = [t for t in oos_trades if t["net"] <= 0]
        wr = len(wins) / n * 100.0
        mean_r = float(np.mean(r_vals))
        std_r = float(np.std(r_vals, ddof=1)) if n > 1 else 0.0

        # 95% Bootstrap Confidence Interval (10,000 resamples)
        np.random.seed(42)
        boot_means = [np.mean(np.random.choice(r_vals, size=n, replace=True)) for _ in range(10000)]
        ci_lo, ci_hi = float(np.percentile(boot_means, 2.5)), float(np.percentile(boot_means, 97.5))

        gross_win = sum(t["net"] for t in wins)
        gross_loss = abs(sum(t["net"] for t in losses))
        pf = (gross_win / gross_loss) if gross_loss > 0 else float("inf")

        tot_gross = sum(t["gross"] for t in oos_trades)
        tot_fees = sum(t["fees"] for t in oos_trades)
        tot_net = sum(t["net"] for t in oos_trades)
        tot_risk = sum(t["risk_1r"] for t in oos_trades)
        fees_in_r = tot_fees / tot_risk if tot_risk > 0 else 0.0

        # Max drawdown across OOS equity curve
        eq = 25000.0
        peak = eq
        max_dd = 0.0
        for t in oos_trades:
            eq += t["net"]
            if eq > peak:
                peak = eq
            dd = (peak - eq) / peak if peak > 0 else 0.0
            if dd > max_dd:
                max_dd = dd

        ci_verdict = "EXCLUDES 0 (Statistically Significant)" if (ci_lo > 0 or ci_hi < 0) else "INCLUDES 0 (Within Noise / Not Distinguishable From Zero)"

        print(f"  Win Rate: {wr:.2f}% ({len(wins)}/{n})")
        print(f"  Expectancy: {mean_r:+.4f}R (std={std_r:.4f}R)")
        print(f"  Profit Factor: {pf:.2f}")
        print(f"  Max Drawdown: {max_dd*100:.2f}%")
        print(f"  Total Gross PnL: ₹{tot_gross:+,.2f}")
        print(f"  Total Fees Paid: ₹{tot_fees:,.2f} ({fees_in_r:.3f}R fee drag)")
        print(f"  Total Net PnL:   ₹{tot_net:+,.2f}")
        print(f"  95% Bootstrap CI: [{ci_lo:+.4f}R, {ci_hi:+.4f}R]")
        print(f"  CI Verdict: {ci_verdict}")

        # Per-strategy breakdown
        by_strat = defaultdict(list)
        for t in oos_trades:
            by_strat[t["strategy"]].append(t)
        print("\n  Per-Strategy Breakdown:")
        for sname, strades in sorted(by_strat.items()):
            sn = len(strades)
            sw = sum(1 for t in strades if t["net"] > 0)
            s_r = float(np.mean([t["net_R"] for t in strades]))
            s_net = sum(t["net"] for t in strades)
            s_gw = sum(t["net"] for t in strades if t["net"] > 0)
            s_gl = abs(sum(t["net"] for t in strades if t["net"] <= 0))
            s_pf = (s_gw / s_gl) if s_gl > 0 else float("inf")
            print(f"    {sname:18s} | N={sn:3d} | WR={sw/sn*100:5.1f}% | Exp={s_r:+.3f}R | PF={s_pf:5.2f} | Net=₹{s_net:+8.2f}")

    # =========================================================================
    # ITEM 11: BASELINES & SUB-COHORT ANALYSIS
    # =========================================================================
    print("\n" + "=" * 70)
    print("ITEM 11: BASELINES & BREAKDOWNS")
    print("=" * 70)

    # 1. Do-nothing benchmark
    print("  Do-Nothing Benchmark: N=0 trades, Gross=₹0.00, Fees=₹0.00, Net=₹0.00, MaxDD=0.00%")

    # 2. 1,000 random-entry shuffles
    print("  Running 1,000 Random-Entry Shuffles...")
    p_val, shuffles = run_random_entry_shuffles(oos_trades, candles_cache, n_trials=1000)
    shuf_mean = float(np.mean(shuffles))
    print(f"  Random-Entry Expectancy (Mean): {shuf_mean:+.4f}R (std={np.std(shuffles):.4f}R)")
    print(f"  Strategy Expectancy:            {mean_r:+.4f}R")
    print(f"  Permutation p-value:            {p_val:.4f} (Probability random entry beats strategy)")

    # 3. Breakdown by Regime
    print("\n  Breakdown by Regime:")
    by_regime = defaultdict(list)
    for t in oos_trades:
        by_regime[t.get("regime", "UNKNOWN")].append(t)
    for r_name, r_trades in sorted(by_regime.items()):
        rn = len(r_trades)
        rw = sum(1 for t in r_trades if t["net"] > 0)
        re_r = float(np.mean([t["net_R"] for t in r_trades]))
        r_net = sum(t["net"] for t in r_trades)
        print(f"    {r_name:20s} | N={rn:3d} | WR={rw/rn*100:5.1f}% | Exp={re_r:+.3f}R | Net=₹{r_net:+8.2f}")

    # 4. Breakdown by Time of Day
    print("\n  Breakdown by Time of Day:")
    def _tod_bucket(t_dt: datetime) -> str:
        tm = t_dt.astimezone(IST).time()
        if tm < dt_time(10, 15):
            return "First Hour (09:15-10:15)"
        elif tm < dt_time(14, 15):
            return "Midday (10:15-14:15)"
        else:
            return "Last Hour (14:15-15:20)"

    by_tod = defaultdict(list)
    for t in oos_trades:
        by_tod[_tod_bucket(t["signal_ts"])].append(t)
    for tod_name in ["First Hour (09:15-10:15)", "Midday (10:15-14:15)", "Last Hour (14:15-15:20)"]:
        td_trades = by_tod.get(tod_name, [])
        if td_trades:
            td_n = len(td_trades)
            td_w = sum(1 for t in td_trades if t["net"] > 0)
            td_r = float(np.mean([t["net_R"] for t in td_trades]))
            td_net = sum(t["net"] for t in td_trades)
            print(f"    {tod_name:25s} | N={td_n:3d} | WR={td_w/td_n*100:5.1f}% | Exp={td_r:+.3f}R | Net=₹{td_net:+8.2f}")

    # 5. Breakdown by ATR Tertile
    print("\n  Breakdown by ATR Tertile:")
    atrs = [t["atr"] for t in oos_trades if t.get("atr")]
    if atrs:
        t_low, t_high = np.percentile(atrs, [33.3, 66.7])
        def _atr_tertile(atr_val: float) -> str:
            if atr_val <= t_low:
                return f"Low ATR (<= {t_low:.2f})"
            elif atr_val <= t_high:
                return f"Mid ATR ({t_low:.2f}..{t_high:.2f})"
            else:
                return f"High ATR (> {t_high:.2f})"
        by_atr = defaultdict(list)
        for t in oos_trades:
            by_atr[_atr_tertile(t["atr"])].append(t)
        for atr_cat in sorted(by_atr.keys()):
            a_trades = by_atr[atr_cat]
            an = len(a_trades)
            aw = sum(1 for t in a_trades if t["net"] > 0)
            ar = float(np.mean([t["net_R"] for t in a_trades]))
            anet = sum(t["net"] for t in a_trades)
            print(f"    {atr_cat:30s} | N={an:3d} | WR={aw/an*100:5.1f}% | Exp={ar:+.3f}R | Net=₹{anet:+8.2f}")

    # =========================================================================
    # ITEM 12: STOP DESIGN COMPARISON
    # =========================================================================
    print("\n" + "=" * 70)
    print("ITEM 12: STOP DESIGN OUT-OF-SAMPLE COMPARISON")
    print("=" * 70)
    print("  Caveat: Scanning multiple stop parameters incurs family-wise error rate inflation.")
    print("          Results reported for analysis only; no code or config parameters modified.")

    stop_modes = [
        ("Current (0.40% floor)", "default"),
        ("ATR 1.5x", "atr_1.5"),
        ("ATR 2.0x", "atr_2.0"),
        ("ATR 3.0x", "atr_3.0"),
        ("Min Notional (1% floor)", "min_notional"),
    ]

    for label, mode in stop_modes:
        mode_trades = []
        for dt in oos_sessions:
            t_list = run_single_session(engine, dt, equity=25000.0, daily_loss_limit=2500.0, equity_floor=20000.0, stop_mode=mode)
            mode_trades.extend(t_list)

        mn = len(mode_trades)
        if mn > 0:
            m_r = float(np.mean([t["net_R"] for t in mode_trades]))
            mw = sum(1 for t in mode_trades if t["net"] > 0)
            m_fees = sum(t["fees"] for t in mode_trades)
            m_risk = sum(t["risk_1r"] for t in mode_trades)
            m_drag = m_fees / m_risk if m_risk > 0 else 0.0
            m_net = sum(t["net"] for t in mode_trades)
            print(f"  {label:24s} | N={mn:3d} | WR={mw/mn*100:5.1f}% | Exp={m_r:+.4f}R | Fee Drag={m_drag:.3f}R | Net=₹{m_net:+9.2f}")


if __name__ == "__main__":
    main()
