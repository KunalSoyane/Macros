"""
scripts/run_phase4h_replay.py — Phase 4h Item 3: Realistic Replay Simulator.

Fixes all look-ahead and fill-price biases from run_phase4g_replay.py:
1. Strict no-lookahead bar slicing: only 1m bars with ts < cur_t and resample_1m_to_timeframe(..., now=cur_t)
   so in-progress bars at cur_t are NEVER used for signal generation.
2. Entry fill at NEXT 5m bar's open (first 1m bar in [cur_t, cur_t + 5m)) + 0.05% slippage,
   with SL/TP re-anchored to actual fill_price (matching PaperBroker B1).
3. Same-bar SL/TP ambiguity: SL is ALWAYS checked first (conservative).
4. Exit slippage (0.05%) + exact round-trip fees via exec.fees.calculate_round_trip_fees().total_fee.
5. Squareoff monitored through 15:05..15:20 5m bars, then closed at 15:20 IST price.
6. Reports per-trade R, win rate, expectancy, profit factor, max drawdown, per-strategy breakdown,
   5-trade fill ledger, and 95% confidence interval on mean R at 10k and 25k equity.
"""
from __future__ import annotations

import math
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.data.audit_guard import enforce_test_environment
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
from exec.fees import calculate_round_trip_fees

IST = timezone(timedelta(hours=5, minutes=30))
SELECTED_PER_CYCLE = 2
MAX_OPEN_POSITIONS = 3
SLIPPAGE_PCT = 0.0005  # 0.05% matching PaperBroker default

SESSION_DATES = [
    "2026-11-09",
    "2026-11-11",
    "2026-11-12",
    "2026-11-18",
    "2026-11-20",
    "2026-11-23",
]


def prepare_signal_bars(candles_1m: list[CandleData], cur_t: datetime) -> list[CandleData]:
    """
    Strictly slice 1m candles strictly BEFORE cur_t (ts < cur_t) and resample
    with now=cur_t so only completed 5m bars are returned (zero look-ahead).
    """
    c_slice = [c for c in candles_1m if c.ts < cur_t]
    return resample_1m_to_timeframe(c_slice, timeframe="5m", exclude_in_progress=True, now=cur_t)


def compute_next_bar_entry(
    candles_1m: list[CandleData],
    cur_t: datetime,
    side: str,
    prop_entry: float,
    prop_sl: float,
    prop_tp: float,
    slippage_pct: float = SLIPPAGE_PCT,
) -> tuple[datetime, float, float, float] | None:
    """
    Find the next 5m bar [cur_t, cur_t + 5m) and fill at its open + slippage.
    Re-anchor SL and TP to fill_price preserving planned SL/TP distances.
    Returns (entry_bar_ts, fill_price, sl, tp) or None if no next bar exists.
    """
    next_end = cur_t + timedelta(minutes=5)
    next_bars = [c for c in candles_1m if cur_t <= c.ts < next_end]
    if not next_bars:
        return None
    next_open = float(next_bars[0].open)
    side_u = side.upper()
    if side_u == "BUY":
        fill_px = round(next_open * (1.0 + slippage_pct), 2)
        sl_dist = max(0.01, prop_entry - prop_sl)
        tp_dist = max(0.01, prop_tp - prop_entry)
        sl = round(fill_px - sl_dist, 2)
        tp = round(fill_px + tp_dist, 2)
    else:
        fill_px = round(next_open * (1.0 - slippage_pct), 2)
        sl_dist = max(0.01, prop_sl - prop_entry)
        tp_dist = max(0.01, prop_entry - prop_tp)
        sl = round(fill_px + sl_dist, 2)
        tp = round(fill_px - tp_dist, 2)
    return cur_t, fill_px, sl, tp


def check_bar_exit(
    side: str,
    sl: float,
    tp: float,
    bar_low: float,
    bar_high: float,
    slippage_pct: float = SLIPPAGE_PCT,
) -> tuple[str, float] | None:
    """
    Check if a 5m bar hits SL or TP.
    Conservative same-bar ambiguity rule: SL is ALWAYS checked before TP.
    Applies adverse slippage to exit price.
    """
    side_u = side.upper()
    if side_u == "BUY":
        if bar_low <= sl:
            return "SL", round(sl * (1.0 - slippage_pct), 2)
        if bar_high >= tp:
            return "TP", round(tp * (1.0 - slippage_pct), 2)
    else:
        if bar_high >= sl:
            return "SL", round(sl * (1.0 + slippage_pct), 2)
        if bar_low <= tp:
            return "TP", round(tp * (1.0 + slippage_pct), 2)
    return None


def load_candles_with_warmup(target_date: str, lookback_days: int = 10) -> dict[str, list[CandleData]]:
    """Load 1m candles for target_date plus prior sessions for EMA-50 warmup."""
    from sqlalchemy import text
    from core.data.db import get_db_session

    start_dt = (datetime.strptime(target_date, "%Y-%m-%d") - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    sql = text("""
        SELECT i.symbol, c.ts, c.open, c.high, c.low, c.close, c.volume
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m'
          AND DATE(c.ts AT TIME ZONE 'Asia/Kolkata') >= :start_dt
          AND DATE(c.ts AT TIME ZONE 'Asia/Kolkata') <= :target_date
          AND i.is_active = true
          AND i.segment = 'EQUITY'
        ORDER BY i.symbol, c.ts ASC
    """)
    by_sym: dict[str, list[CandleData]] = defaultdict(list)
    with get_db_session() as session:
        rows = session.execute(sql, {"start_dt": start_dt, "target_date": target_date}).fetchall()
    for sym, ts, o, h, l, c, v in rows:
        by_sym[sym].append(
            CandleData(symbol=sym, ts=ts, open=float(o), high=float(h), low=float(l), close=float(c), volume=float(v), interval="1m")
        )
    return dict(by_sym)


def _close_trade(
    sym: str,
    pos: dict[str, Any],
    exit_px: float,
    exit_ts: datetime,
    reason: str,
) -> dict[str, Any]:
    qty = pos["qty"]
    entry_px = pos["entry"]
    side = pos["side"]
    gross = (exit_px - entry_px) * qty if side == "BUY" else (entry_px - exit_px) * qty
    fees = calculate_round_trip_fees(
        entry_px * qty, exit_px * qty, side, product="equity_intraday", segment="EQUITY"
    ).total_fee
    net = gross - fees
    risk_1r = max(0.01, abs(entry_px - pos["sl"]) * qty)
    net_r = net / risk_1r
    return {
        "symbol": sym,
        "strategy": pos["strategy"],
        "side": side,
        "qty": qty,
        "signal_ts": pos["signal_ts"],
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
    }


def run_session(
    date_str: str,
    equity: float,
    max_cost_r: float = 0.25,
    daily_loss_limit: float | None = None,
    equity_floor: float | None = None,
) -> dict[str, Any] | None:
    candles_by_sym = load_candles_with_warmup(date_str)
    if not candles_by_sym:
        return None

    loss_limit = daily_loss_limit if daily_loss_limit is not None else equity * 0.10
    eq_floor = equity_floor if equity_floor is not None else equity * 0.80

    strategies = [
        MomentumStrategy(equity=equity),
        MeanReversionStrategy(equity=equity),
        VWAPPullbackStrategy(equity=equity),
        DonchianBreakoutStrategy(equity=equity),
        SqueezeBreakoutStrategy(equity=equity),
    ]
    clf = RegimeClassifier()

    cycles_run = 0
    fee_gate_evals = 0
    fee_gate_passes = 0
    fee_gate_rejects = 0
    total_props = 0
    total_selected = 0
    open_positions: dict[str, dict[str, Any]] = {}
    closed_trades: list[dict[str, Any]] = []
    cur_equity = equity
    daily_pnl = 0.0
    equity_curve = [cur_equity]
    errors = 0

    start_dt = datetime.strptime(f"{date_str} 09:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    end_dt = datetime.strptime(f"{date_str} 15:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    sq_dt = datetime.strptime(f"{date_str} 15:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)

    def _process_exits_for_bar(bar_start: datetime) -> None:
        nonlocal cur_equity, daily_pnl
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
                tr = _close_trade(sym, pos, exit_px, bar_start, reason)
                cur_equity += tr["net"]
                daily_pnl += tr["net"]
                equity_curve.append(cur_equity)
                closed_trades.append(tr)
                del open_positions[sym]

    t0 = time.time()
    cur_t = start_dt
    while cur_t <= end_dt:
        cycles_run += 1

        # 1. Generate signals strictly from bars < cur_t
        if daily_pnl > -loss_limit and cur_equity > eq_floor:
            cycle_proposals = []
            for sym, c_list in candles_by_sym.items():
                bars_5m = prepare_signal_bars(c_list, cur_t)
                if len(bars_5m) < 51:
                    continue
                try:
                    snap = compute_snapshot(
                        sym,
                        highs=[b.high for b in bars_5m],
                        lows=[b.low for b in bars_5m],
                        closes=[b.close for b in bars_5m],
                        volumes=[b.volume for b in bars_5m],
                        opens=[b.open for b in bars_5m],
                    )
                    reg = clf.classify([snap], symbol=sym)
                except Exception:
                    errors += 1
                    continue

                fee_gate_evals += 1
                viab = check_fee_viability(
                    price=snap.last_close,
                    atr=snap.atr_14,
                    equity=cur_equity,
                    max_cost_r=max_cost_r,
                    product="equity_intraday",
                )
                if not viab.viable:
                    fee_gate_rejects += 1
                    continue
                fee_gate_passes += 1

                for strat in strategies:
                    strat.equity = cur_equity
                    prop = strat.generate(sym, snap, reg)
                    if prop is not None:
                        total_props += 1
                        cycle_proposals.append((prop, viab.size_result.qty))

            # 2. Select top SELECTED_PER_CYCLE=2 and fill at NEXT bar open [cur_t, cur_t+5m)
            cycle_proposals.sort(key=lambda x: x[0].confidence, reverse=True)
            selected = cycle_proposals[:SELECTED_PER_CYCLE]
            total_selected += len(selected)
            for prop, qty in selected:
                if prop.symbol in open_positions or len(open_positions) >= MAX_OPEN_POSITIONS or qty <= 0:
                    continue
                fill_info = compute_next_bar_entry(
                    candles_by_sym.get(prop.symbol, []),
                    cur_t=cur_t,
                    side=prop.side,
                    prop_entry=prop.entry_price,
                    prop_sl=prop.sl,
                    prop_tp=prop.tp,
                )
                if fill_info is None:
                    continue
                entry_bar_ts, fill_px, sl, tp = fill_info
                open_positions[prop.symbol] = {
                    "strategy": prop.strategy,
                    "side": prop.side.upper(),
                    "qty": qty,
                    "signal_ts": cur_t,
                    "entry_bar_ts": entry_bar_ts,
                    "entry": fill_px,
                    "sl": sl,
                    "tp": tp,
                }

        # 3. Advance through the [cur_t, cur_t+5m) bar to check SL/TP on all open positions
        _process_exits_for_bar(cur_t)
        cur_t += timedelta(minutes=5)

    # Monitor 15:05, 15:10, 15:15 bars before 15:20 squareoff
    while cur_t < sq_dt:
        _process_exits_for_bar(cur_t)
        cur_t += timedelta(minutes=5)

    # Squareoff remaining open positions at 15:20 IST price (with exit slippage)
    for sym, pos in list(open_positions.items()):
        c_day = [c for c in candles_by_sym.get(sym, []) if c.ts <= sq_dt]
        raw_px = float(c_day[-1].close) if c_day else pos["entry"]
        exit_px = round(raw_px * (1.0 - SLIPPAGE_PCT), 2) if pos["side"] == "BUY" else round(raw_px * (1.0 + SLIPPAGE_PCT), 2)
        tr = _close_trade(sym, pos, exit_px, sq_dt, "squareoff")
        cur_equity += tr["net"]
        daily_pnl += tr["net"]
        equity_curve.append(cur_equity)
        closed_trades.append(tr)
        del open_positions[sym]

    peak = equity_curve[0]
    max_dd = 0.0
    for e in equity_curve:
        if e > peak:
            peak = e
        dd = (peak - e) / peak if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd

    return {
        "date": date_str,
        "cycles": cycles_run,
        "fee_evals": fee_gate_evals,
        "fee_pass": fee_gate_passes,
        "fee_rej": fee_gate_rejects,
        "props": total_props,
        "selected": total_selected,
        "trades": closed_trades,
        "max_dd_pct": round(max_dd * 100, 2),
        "errors": errors,
        "dur": round(time.time() - t0, 2),
    }


def summarize_trades(trades: list[dict[str, Any]], label: str) -> None:
    n = len(trades)
    print(f"\n=== SUMMARY: {label} (N={n} trades) ===")
    if n == 0:
        print("  No trades executed.")
        return
    r_vals = [t["net_R"] for t in trades]
    wins = [t for t in trades if t["net"] > 0]
    losses = [t for t in trades if t["net"] <= 0]
    win_rate = (len(wins) / n) * 100.0
    mean_r = sum(r_vals) / n
    std_r = math.sqrt(sum((r - mean_r) ** 2 for r in r_vals) / max(1, n - 1)) if n > 1 else 0.0
    se_r = std_r / math.sqrt(n) if n > 0 else 0.0
    # Normal / conservative t-multiplier (~2.0 for N>=15, 2.09 for N=20, 2.26 for N=10)
    t_crit = 1.96 if n >= 30 else 2.13
    ci_lo = mean_r - t_crit * se_r
    ci_hi = mean_r + t_crit * se_r
    gross_win = sum(t["net"] for t in wins)
    gross_loss = abs(sum(t["net"] for t in losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else float("inf")
    tot_gross = sum(t["gross"] for t in trades)
    tot_fees = sum(t["fees"] for t in trades)
    tot_net = sum(t["net"] for t in trades)

    print(f"  Win Rate: {win_rate:.1f}% ({len(wins)}/{n}) | Expectancy: {mean_r:+.3f}R (std={std_r:.3f}R)")
    print(f"  95% CI on Expectancy: [{ci_lo:+.3f}R, {ci_hi:+.3f}R] -> {'WITHIN NOISE (0 in CI)' if ci_lo <= 0 <= ci_hi else 'SIGNIFICANT'}")
    print(f"  Profit Factor: {pf:.2f} | Gross: {tot_gross:+.2f} | Fees: {tot_fees:.2f} | Net: {tot_net:+.2f}")

    by_strat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trades:
        by_strat[t["strategy"]].append(t)
    print("  Per-Strategy Breakdown:")
    for sname, strades in sorted(by_strat.items()):
        sn = len(strades)
        sw = sum(1 for t in strades if t["net"] > 0)
        s_r = sum(t["net_R"] for t in strades) / sn
        s_net = sum(t["net"] for t in strades)
        s_gw = sum(t["net"] for t in strades if t["net"] > 0)
        s_gl = abs(sum(t["net"] for t in strades if t["net"] <= 0))
        s_pf = (s_gw / s_gl) if s_gl > 0 else float("inf")
        print(f"    {sname:18s} | N={sn:2d} | WR={sw/sn*100:5.1f}% | Exp={s_r:+.3f}R | PF={s_pf:5.2f} | Net={s_net:+.2f}")


def main() -> None:
    test_db_url = "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test"
    redis_pw = os.environ.get("REDIS_PASSWORD", "")
    test_redis_url = f"redis://:{redis_pw}@redis:6379/1"
    os.environ["DATABASE_URL"] = test_db_url
    os.environ["REDIS_DB"] = "1"
    os.environ["MACROS_ENV"] = "paper"
    enforce_test_environment(custom_db_url=test_db_url, custom_redis_url=test_redis_url)

    for label, eq, dll, floor in [
        ("10k (Default Limits)", 10000.0, 1000.0, 8000.0),
        ("25k (Scaled Limits)", 25000.0, 2500.0, 20000.0),
    ]:
        all_trades: list[dict[str, Any]] = []
        max_dds: list[float] = []
        print(f"\n==================== {label} ====================")
        for dt in SESSION_DATES:
            res = run_session(dt, equity=eq, max_cost_r=0.25, daily_loss_limit=dll, equity_floor=floor)
            if res is None:
                continue
            tr = res["trades"]
            all_trades.extend(tr)
            max_dds.append(res["max_dd_pct"])
            net = sum(t["net"] for t in tr)
            gross = sum(t["gross"] for t in tr)
            print(
                f"  {dt}: cycles={res['cycles']} fee_pass={res['fee_pass']}/{res['fee_evals']} "
                f"props={res['props']} fills={len(tr)} gross={gross:+.2f} net={net:+.2f} maxDD={res['max_dd_pct']:.2f}%"
            )
        summarize_trades(all_trades, label)
        print(f"  Max Intraday Drawdown across sessions: {max(max_dds) if max_dds else 0.0:.2f}%")
        if all_trades:
            print("\n  --- Fill Ledger (first 5 trades) ---")
            for t in all_trades[:5]:
                print(
                    f"    {t['symbol']:10s} | {t['strategy']:16s} | {t['side']:4s} | qty={t['qty']:3d} | "
                    f"sig={t['signal_ts'].strftime('%m-%d %H:%M')} | ent={t['entry_bar_ts'].strftime('%H:%M')}@{t['entry_px']:.2f} | "
                    f"ext={t['exit_bar_ts'].strftime('%H:%M')}@{t['exit_px']:.2f} ({t['reason']:9s}) | "
                    f"gross={t['gross']:+7.2f} fees={t['fees']:5.2f} net={t['net']:+7.2f} ({t['net_R']:+.2f}R)"
                )


if __name__ == "__main__":
    main()
