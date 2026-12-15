"""
scripts/run_phase4g_replay.py — Phase 4g Tier 3 Item 14:
1. Uses 5-session warmup (matching live engine) so ALL 69 cycles (09:20-15:00 IST) evaluate with 0 errors.
2. Compares 2026-11-23 09:30 IST cycle (at equity=14405.59 and equity=10000.0) against live (TATASTEEL momentum SELL)
   including per-symbol regimes and fee-gate pass list.
3. Runs all 69 cycles on 2026-11-23 (and 2026-11-09, 11, 12, 18, 20) with simulated fills, SL/TP/squareoff exits,
   gross and net-of-fees PnL, max drawdown, and per-strategy breakdown.
"""
from __future__ import annotations

import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.data.audit_guard import enforce_test_environment

TEST_DB_URL = "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test"
_redis_pw = os.environ.get("REDIS_PASSWORD", "")
TEST_REDIS_URL = f"redis://:{_redis_pw}@redis:6379/1"

os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ["REDIS_DB"] = "1"
os.environ["MACROS_ENV"] = "paper"

enforce_test_environment(custom_db_url=TEST_DB_URL, custom_redis_url=TEST_REDIS_URL)

from sqlalchemy import text
from core.data.db import get_db_session
from core.data.validator import CandleData
from core.data.resampler import resample_1m_to_timeframe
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

SESSION_DATES = [
    "2026-11-09",
    "2026-11-11",
    "2026-11-12",
    "2026-11-18",
    "2026-11-20",
    "2026-11-23",
]


def load_candles_with_warmup(target_date: str, lookback_days: int = 10) -> dict[str, list[CandleData]]:
    """Load 1m candles for target_date plus prior sessions for EMA-50 warmup."""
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


def compare_1123_0930(candles_by_sym: dict[str, list[CandleData]]) -> None:
    """Compare replayed 2026-11-23 09:30 IST cycle against live (TATASTEEL momentum SELL)."""
    t_0930 = datetime.strptime("2026-11-23 09:30:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    clf = RegimeClassifier()
    strats_14k = [
        MomentumStrategy(equity=14405.59),
        MeanReversionStrategy(equity=14405.59),
        VWAPPullbackStrategy(equity=14405.59),
        DonchianBreakoutStrategy(equity=14405.59),
        SqueezeBreakoutStrategy(equity=14405.59),
    ]

    regime_counts: dict[str, int] = defaultdict(int)
    fee_pass_10k: list[str] = []
    fee_pass_14k: list[str] = []
    props_14k = []
    tatasteel_info = ""

    for sym, c_list in sorted(candles_by_sym.items()):
        c_slice = [c for c in c_list if c.ts <= t_0930]
        bars = resample_1m_to_timeframe(c_slice, timeframe="5m", exclude_in_progress=True)
        if len(bars) < 51:
            continue
        snap = compute_snapshot(
            sym,
            highs=[b.high for b in bars],
            lows=[b.low for b in bars],
            closes=[b.close for b in bars],
            volumes=[b.volume for b in bars],
            opens=[b.open for b in bars],
        )
        reg = clf.classify([snap], symbol=sym)
        reg_lbl = str(getattr(reg, "regime_label", reg))
        regime_counts[reg_lbl] += 1

        v10 = check_fee_viability(price=snap.last_close, atr=snap.atr_14, equity=10000.0, max_cost_r=0.25, product="equity_intraday")
        v14 = check_fee_viability(price=snap.last_close, atr=snap.atr_14, equity=14405.59, max_cost_r=0.25, product="equity_intraday")
        if v10.viable:
            fee_pass_10k.append(sym)
        if v14.viable:
            fee_pass_14k.append(sym)
            for s in strats_14k:
                p = s.generate(sym, snap, reg)
                if p is not None:
                    props_14k.append(p)
        if sym == "TATASTEEL":
            tatasteel_info = (
                f"TATASTEEL close={snap.last_close:.2f} atr={snap.atr_14:.3f} regime={reg_lbl} "
                f"v10_viable={v10.viable}(fee_R={v10.size_result.fee_R:.3f}) "
                f"v14_viable={v14.viable}(fee_R={v14.size_result.fee_R:.3f})"
            )

    print("\n=== 2026-11-23 09:30 IST CYCLE COMPARISON (5-session warmup) ===")
    print(f"Regimes across 54 symbols: {dict(regime_counts)}")
    print(f"Fee-gate pass @ equity=10000.0: {len(fee_pass_10k)}/54 -> {fee_pass_10k}")
    print(f"Fee-gate pass @ equity=14405.59: {len(fee_pass_14k)}/54 -> {fee_pass_14k[:10]}{'...' if len(fee_pass_14k)>10 else ''}")
    print(f"TATASTEEL detail: {tatasteel_info}")
    print(f"Proposals @ equity=14405.59 ({len(props_14k)} total):")
    for p in props_14k[:10]:
        print(f"  {p.strategy} | {p.symbol} | {p.side} | conf={p.confidence:.4f} | entry={p.entry_price:.2f} | sl={p.sl:.2f} | tp={p.tp:.2f}")


def run_session(date_str: str, profile_name: str, equity: float, max_cost_r: float) -> dict | None:
    candles_by_sym = load_candles_with_warmup(date_str)
    if not candles_by_sym:
        return None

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
    strat_props: dict[str, dict] = {
        s.name: {"proposals": 0, "buy": 0, "sell": 0, "fills": 0, "gross_pnl": 0.0, "net_pnl": 0.0}
        for s in strategies
    }
    total_selected = 0
    open_positions: dict[str, dict] = {}
    closed_trades: list[dict] = []
    exits_by_reason = {"SL": 0, "TP": 0, "squareoff": 0}
    cur_equity = equity
    equity_curve = [cur_equity]
    errors = 0

    start_dt = datetime.strptime(f"{date_str} 09:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    end_dt = datetime.strptime(f"{date_str} 15:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    sq_dt = datetime.strptime(f"{date_str} 15:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)

    t0 = time.time()
    cur_t = start_dt
    while cur_t <= end_dt:
        cycles_run += 1
        # Check open positions against 5m bar ending at cur_t for SL/TP exits
        for sym in list(open_positions.keys()):
            pos = open_positions[sym]
            bars_now = [c for c in candles_by_sym.get(sym, []) if (cur_t - timedelta(minutes=5)) < c.ts <= cur_t]
            if not bars_now:
                continue
            bar_hi = max(c.high for c in bars_now)
            bar_lo = min(c.low for c in bars_now)
            exit_px = None
            reason = None
            if pos["side"] == "BUY":
                if bar_lo <= pos["sl"]:
                    exit_px, reason = pos["sl"], "SL"
                elif bar_hi >= pos["tp"]:
                    exit_px, reason = pos["tp"], "TP"
            else:
                if bar_hi >= pos["sl"]:
                    exit_px, reason = pos["sl"], "SL"
                elif bar_lo <= pos["tp"]:
                    exit_px, reason = pos["tp"], "TP"

            if reason is not None and exit_px is not None:
                qty = pos["qty"]
                gross = (exit_px - pos["entry"]) * qty if pos["side"] == "BUY" else (pos["entry"] - exit_px) * qty
                fees = calculate_round_trip_fees(pos["entry"] * qty, exit_px * qty, pos["side"], product="equity_intraday", segment="EQUITY").total_fee
                net = gross - fees
                cur_equity += net
                equity_curve.append(cur_equity)
                exits_by_reason[reason] += 1
                strat_props[pos["strategy"]]["gross_pnl"] += gross
                strat_props[pos["strategy"]]["net_pnl"] += net
                closed_trades.append({"sym": sym, "strategy": pos["strategy"], "reason": reason, "gross": gross, "net": net})
                del open_positions[sym]

        cycle_proposals = []
        for sym, c_list in candles_by_sym.items():
            c_slice = [c for c in c_list if c.ts <= cur_t]
            bars_5m = resample_1m_to_timeframe(c_slice, timeframe="5m", exclude_in_progress=True)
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
            viab = check_fee_viability(price=snap.last_close, atr=snap.atr_14, equity=cur_equity, max_cost_r=max_cost_r, product="equity_intraday")
            if not viab.viable:
                fee_gate_rejects += 1
                continue
            fee_gate_passes += 1

            for strat in strategies:
                prop = strat.generate(sym, snap, reg)
                if prop is not None:
                    strat_props[strat.name]["proposals"] += 1
                    if prop.side.upper() == "BUY":
                        strat_props[strat.name]["buy"] += 1
                    else:
                        strat_props[strat.name]["sell"] += 1
                    cycle_proposals.append((prop, viab.size_result.qty))

        # Select top SELECTED_PER_CYCLE=2 and open positions respecting per-symbol guard & MAX_OPEN_POSITIONS
        cycle_proposals.sort(key=lambda x: x[0].confidence, reverse=True)
        selected = cycle_proposals[:SELECTED_PER_CYCLE]
        total_selected += len(selected)
        for prop, qty in selected:
            if prop.symbol in open_positions or len(open_positions) >= MAX_OPEN_POSITIONS or qty <= 0:
                continue
            open_positions[prop.symbol] = {
                "strategy": prop.strategy,
                "side": prop.side.upper(),
                "qty": qty,
                "entry": prop.entry_price,
                "sl": prop.sl,
                "tp": prop.tp,
            }
            strat_props[prop.strategy]["fills"] += 1

        cur_t += timedelta(minutes=5)

    # Square-off remaining open positions at 15:20 (or last available close)
    for sym, pos in list(open_positions.items()):
        c_day = [c for c in candles_by_sym.get(sym, []) if c.ts <= sq_dt]
        exit_px = c_day[-1].close if c_day else pos["entry"]
        qty = pos["qty"]
        gross = (exit_px - pos["entry"]) * qty if pos["side"] == "BUY" else (pos["entry"] - exit_px) * qty
        fees = calculate_round_trip_fees(pos["entry"] * qty, exit_px * qty, pos["side"], product="equity_intraday", segment="EQUITY").total_fee
        net = gross - fees
        cur_equity += net
        equity_curve.append(cur_equity)
        exits_by_reason["squareoff"] += 1
        strat_props[pos["strategy"]]["gross_pnl"] += gross
        strat_props[pos["strategy"]]["net_pnl"] += net
        closed_trades.append({"sym": sym, "strategy": pos["strategy"], "reason": "squareoff", "gross": gross, "net": net})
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
        "profile": profile_name,
        "cycles": cycles_run,
        "fee_evals": fee_gate_evals,
        "fee_pass": fee_gate_passes,
        "fee_rej": fee_gate_rejects,
        "props": sum(s["proposals"] for s in strat_props.values()),
        "selected": total_selected,
        "fills": len(closed_trades),
        "exits": exits_by_reason,
        "gross_pnl": round(sum(t["gross"] for t in closed_trades), 2),
        "net_pnl": round(sum(t["net"] for t in closed_trades), 2),
        "max_dd_pct": round(max_dd * 100, 2),
        "errors": errors,
        "strat_props": strat_props,
        "dur": round(time.time() - t0, 2),
    }


def main() -> None:
    candles_1123 = load_candles_with_warmup("2026-11-23")
    compare_1123_0930(candles_1123)

    for label, eq, mcr in [
        ("PROFILE A: DEFAULT (INR10k, MAX_COST_R=0.25)", 10_000.0, 0.25),
        ("PROFILE A-LIVE-EQ: 2026-11-23 PHANTOM EQ (INR14405.59, MAX_COST_R=0.25)", 14_405.59, 0.25),
        ("PROFILE B: EXERCISE (INR100k, MAX_COST_R=10.0) [plumbing]", 100_000.0, 10.0),
    ]:
        print(f"\n=== {label} ===")
        print("Date       | Cyc | FeeEval | Pass | Rej  | Props | Sel | Fills | SL/TP/SqOff | GrossPnL | NetPnL  | MaxDD% | Err | Dur")
        print("-" * 118)
        dates = ["2026-11-23"] if "14405.59" in label else SESSION_DATES
        for d in dates:
            r = run_session(d, label, eq, mcr)
            if not r:
                continue
            ex = r["exits"]
            ex_s = f"{ex['SL']}/{ex['TP']}/{ex['squareoff']}"
            print(
                f"{r['date']} | {r['cycles']:<3} | {r['fee_evals']:<7} | {r['fee_pass']:<4} | {r['fee_rej']:<4} | "
                f"{r['props']:<5} | {r['selected']:<3} | {r['fills']:<5} | {ex_s:<11} | "
                f"{r['gross_pnl']:>8.2f} | {r['net_pnl']:>7.2f} | {r['max_dd_pct']:>5.2f}% | {r['errors']:<3} | {r['dur']:.2f}s"
            )
            for sname, s in r["strat_props"].items():
                if s["proposals"] > 0 or s["fills"] > 0:
                    print(
                        f"    {sname:<20} props={s['proposals']} (B={s['buy']}/S={s['sell']}) "
                        f"fills={s['fills']} gross={s['gross_pnl']:.2f} net={s['net_pnl']:.2f}"
                    )


if __name__ == "__main__":
    main()
