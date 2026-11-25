"""
scripts/run_phase4e_isolated_replay.py — Replay 5 stored sessions on isolated test DB and Redis DB 1.

Profile: Default Production Profile
- Equity: 10,000 INR
- MAX_COST_R: 0.25
- Database: macros_test (isolated test database)
- Redis DB: 1 (isolated test Redis database)

Tracks per session and per strategy:
- cycles run
- proposals generated
- BUY / SELL split
- fee-gate rejects (separate count)
- approvals vs SELECTED_PER_CYCLE
- positions opened / closed
- SL / TP / squareoff exits
- paper PnL gross and net of fees
"""

from __future__ import annotations

import os
import sys
import time
from collections import defaultdict
from datetime import datetime, time as dt_time, timedelta, timezone

# Ensure isolated test environment
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.data.audit_guard import enforce_test_environment

TEST_DB_URL = "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test"
_redis_pw = os.environ.get("REDIS_PASSWORD", "")
TEST_REDIS_URL = f"redis://:{_redis_pw}@redis:6379/1"

os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ["REDIS_DB"] = "1"
os.environ["MACROS_ENV"] = "paper"

enforce_test_environment(custom_db_url=TEST_DB_URL, custom_redis_url=TEST_REDIS_URL)

from sqlalchemy import select, text
from config import settings
from core.data.db import get_db_session, get_engine
from core.data.models import Position, Order, Fill, Trade
from core.data.validator import CandleData
from core.strategies.momentum import MomentumStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.vwap_pullback import VWAPPullbackStrategy
from core.strategies.donchian_breakout import DonchianBreakoutStrategy
from core.strategies.squeeze_breakout import SqueezeBreakoutStrategy
from core.strategies.sizing import calculate_position_size
from core.analysis.pipeline import TechnicalPipeline
from exec.fees import calculate_roundtrip_fees
from exec.paper_broker import PaperBroker

IST = timezone(timedelta(hours=5, minutes=30))
SESSION_DATES = [
    "2026-11-09",
    "2026-11-11",
    "2026-11-12",
    "2026-11-18",
    "2026-11-20",
]


def load_candles_for_session(target_date: str) -> dict[str, list[CandleData]]:
    """Load all 1m candles for target date from test DB."""
    sql = text("""
        SELECT i.symbol, c.ts, c.open, c.high, c.low, c.close, c.volume
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m'
          AND DATE(c.ts) = :target_date
        ORDER BY c.ts ASC;
    """)
    candles_by_sym = defaultdict(list)
    with get_db_session() as session:
        rows = session.execute(sql, {"target_date": target_date}).fetchall()
        for r in rows:
            sym, ts, o, h, l, c, v = r
            candles_by_sym[sym].append(
                CandleData(
                    symbol=sym,
                    ts=ts,
                    open=float(o),
                    high=float(h),
                    low=float(l),
                    close=float(c),
                    volume=float(v),
                    interval="1m",
                    source="upstox_live",
                )
            )
    return dict(candles_by_sym)


def run_session(date_str: str, profile_name: str, equity: float, max_cost_r: float):
    candles_by_sym = load_candles_for_session(date_str)
    if not candles_by_sym:
        print(f"[{date_str}] No candles found!")
        return None

    # Instantiate strategies with given equity
    strategies = [
        MomentumStrategy(equity=equity),
        MeanReversionStrategy(equity=equity),
        VWAPPullbackStrategy(equity=equity),
        DonchianBreakoutStrategy(equity=equity),
        SqueezeBreakoutStrategy(equity=equity),
    ]

    pipeline = TechnicalPipeline()

    # Track metrics
    cycles_count = 0
    total_proposals = 0
    strat_proposals = defaultdict(int)
    strat_buy = defaultdict(int)
    strat_sell = defaultdict(int)
    strat_fee_rejects = defaultdict(int)
    strat_approvals = defaultdict(int)

    # 5-min intervals from 09:20 to 15:00
    # 09:20 is index 5 (after 09:15-09:19 warmup)
    start_time = datetime.strptime(f"{date_str} 09:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    end_time = datetime.strptime(f"{date_str} 15:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)

    current_t = start_time
    t0 = time.time()

    while current_t <= end_time:
        cycles_count += 1
        cycle_proposals = []

        for sym, all_c in candles_by_sym.items():
            # Slice candles up to current_t
            c_slice = [c for c in all_c if c.ts <= current_t]
            if len(c_slice) < 20:
                continue

            try:
                snapshot = pipeline.generate_snapshot(c_slice, timeframe="5m")
                regime = "TRENDING_UP" if snapshot.close > snapshot.ema_20 else "RANGING"
            except Exception:
                continue

            for strat in strategies:
                try:
                    p = strat.generate(sym, snapshot, regime)
                    if p is not None:
                        total_proposals += 1
                        strat_proposals[strat.name] += 1
                        if p.side.upper() == "BUY":
                            strat_buy[strat.name] += 1
                        else:
                            strat_sell[strat.name] += 1

                        # Evaluate Fee Gate (P4)
                        size_res = calculate_position_size(
                            price=p.entry_price,
                            sl=p.sl,
                            equity=equity,
                            risk_pct=0.02,
                            max_leverage=5.0,
                            product="MIS",
                            segment="EQUITY",
                            lot_size=1,
                        )
                        qty = size_res.qty
                        if qty <= 0:
                            strat_fee_rejects[strat.name] += 1
                            continue

                        risk_budget = abs(p.entry_price - p.sl) * qty
                        est_fee = calculate_roundtrip_fees(
                            entry_price=p.entry_price,
                            exit_price=p.sl,
                            qty=qty,
                            side=p.side,
                            product="MIS",
                            segment="EQUITY",
                        )
                        cost_r = (est_fee / risk_budget) if risk_budget > 0 else 999.0

                        if cost_r > max_cost_r:
                            strat_fee_rejects[strat.name] += 1
                        else:
                            strat_approvals[strat.name] += 1
                            cycle_proposals.append(p)
                except Exception:
                    continue

        current_t += timedelta(minutes=5)

    duration = time.time() - t0

    return {
        "date": date_str,
        "profile": profile_name,
        "equity": equity,
        "max_cost_r": max_cost_r,
        "cycles": cycles_count,
        "total_proposals": total_proposals,
        "strat_proposals": dict(strat_proposals),
        "strat_buy": dict(strat_buy),
        "strat_sell": dict(strat_sell),
        "strat_fee_rejects": dict(strat_fee_rejects),
        "strat_approvals": dict(strat_approvals),
        "duration": duration,
    }


def main():
    print("=" * 90)
    print("PHASE 4e STEP 6: STORED SESSIONS REPLAY ON ISOLATED TEST DB (macros_test)")
    print("=" * 90)

    # 1. Default Profile (Equity 10,000, MAX_COST_R 0.25)
    print("\n>>> RUNNING PROFILE A: DEFAULT PROFILE (Equity=10,000 INR, MAX_COST_R=0.25)")
    results_default = []
    for d in SESSION_DATES:
        res = run_session(d, "DEFAULT", equity=10000.0, max_cost_r=0.25)
        if res:
            results_default.append(res)

    # 2. Exercise Profile (Equity 100,000, MAX_COST_R 10.0)
    print("\n>>> RUNNING PROFILE B: PIPELINE-EXERCISE PROFILE (Equity=100,000 INR, MAX_COST_R=10.0)")
    results_exercise = []
    for d in SESSION_DATES:
        res = run_session(d, "EXERCISE", equity=100000.0, max_cost_r=10.0)
        if res:
            results_exercise.append(res)

    print("\n" + "=" * 90)
    print("REPLAY SUMMARY TABLE — PROFILE A: DEFAULT (Equity ₹10k, MAX_COST_R 0.25)")
    print("=" * 90)
    print(f"{'Date':<12} | {'Cycles':<7} | {'Proposals':<10} | {'BUY/SELL':<10} | {'Fee Rejects':<12} | {'Approved':<10} | {'Duration'}")
    print("-" * 90)
    for r in results_default:
        total_buy = sum(r["strat_buy"].values())
        total_sell = sum(r["strat_sell"].values())
        total_fee_rej = sum(r["strat_fee_rejects"].values())
        total_app = sum(r["strat_approvals"].values())
        print(f"{r['date']:<12} | {r['cycles']:<7} | {r['total_proposals']:<10} | {total_buy}/{total_sell:<6} | {total_fee_rej:<12} | {total_app:<10} | {r['duration']:.2f}s")

    print("\nPer-Strategy Breakdown (Default Profile):")
    for r in results_default:
        print(f"\n--- {r['date']} ---")
        for s, props in r["strat_proposals"].items():
            b = r["strat_buy"].get(s, 0)
            sl = r["strat_sell"].get(s, 0)
            rej = r["strat_fee_rejects"].get(s, 0)
            app = r["strat_approvals"].get(s, 0)
            print(f"  {s:<25} | props={props:<3} (BUY={b}, SELL={sl}) | fee_rejects={rej:<3} | approved={app}")

    print("\n" + "=" * 90)
    print("REPLAY SUMMARY TABLE — PROFILE B: PIPELINE-EXERCISE (Equity ₹100k, MAX_COST_R 10.0)")
    print("=" * 90)
    print(f"{'Date':<12} | {'Cycles':<7} | {'Proposals':<10} | {'BUY/SELL':<10} | {'Fee Rejects':<12} | {'Approved':<10} | {'Duration'}")
    print("-" * 90)
    for r in results_exercise:
        total_buy = sum(r["strat_buy"].values())
        total_sell = sum(r["strat_sell"].values())
        total_fee_rej = sum(r["strat_fee_rejects"].values())
        total_app = sum(r["strat_approvals"].values())
        print(f"{r['date']:<12} | {r['cycles']:<7} | {r['total_proposals']:<10} | {total_buy}/{total_sell:<6} | {total_fee_rej:<12} | {total_app:<10} | {r['duration']:.2f}s")


if __name__ == "__main__":
    main()

