"""
macros/scripts/run_phase4_stored_replays.py — Replay 5 stored sessions through run_cycle.

Profile: Pipeline-Exercise Profile (Paper Mode — NOT FOR PERFORMANCE EVALUATION)
Metrics logged per session:
- Session date & candles loaded per symbol
- Regimes determined per symbol
- Per-strategy proposals evaluated & generated
- Stop distance in % (abs(price - sl) / price * 100)
- Stop distance in 5m-ATR multiples (abs(price - sl) / atr_14)
- Duration and cycle summary
"""

from __future__ import annotations

import os
import sys
import time
import logging
from datetime import datetime, timezone
from sqlalchemy import text

# Configure environment
os.environ["MACROS_ENV"] = "paper"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import settings
from core.data.db import get_db_session
from core.data.validator import CandleData
from core.engine import TradingEngine
from core.data.client_upstox import UpstoxDataClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("phase4_replay")

# Dates for 5 stored sessions
SESSION_DATES = [
    "2026-11-09",
    "2026-11-11",
    "2026-11-12",
    "2026-11-18",
    "2026-11-20",
]


def load_candles_for_date(target_date: str):
    """Load stored 1m real candles for a specific date from PostgreSQL."""
    sql = text("""
        SELECT i.symbol, c.ts, c.open, c.high, c.low, c.close, c.volume, c.interval, c.source
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m'
          AND c.source = 'upstox_live'
          AND DATE(c.ts) = :target_date
        ORDER BY c.ts ASC
    """)
    candles_by_sym = {}
    with get_db_session() as session:
        rows = session.execute(sql, {"target_date": target_date}).fetchall()
        for r in rows:
            sym = r[0]
            if sym not in candles_by_sym:
                candles_by_sym[sym] = []
            candles_by_sym[sym].append(
                CandleData(
                    symbol=sym,
                    ts=r[1],
                    open=float(r[2]),
                    high=float(r[3]),
                    low=float(r[4]),
                    close=float(r[5]),
                    volume=float(r[6]),
                    interval=r[7],
                    source=r[8],
                )
            )
    return candles_by_sym


def run_session_replay(target_date: str):
    candles_by_sym = load_candles_for_date(target_date)
    if not candles_by_sym:
        print(f"No stored candles found for date {target_date}")
        return None

    # Apply pipeline-exercise profile
    object.__setattr__(settings, "ENTRY_CUTOFF_IST", "23:59")
    object.__setattr__(settings, "MAX_COST_R", 10.0)  # Relaxed for pipeline exercise to evaluate full proposal generation
    TradingEngine._is_market_open = lambda self: True

    engine = TradingEngine()
    if engine.r:
        engine.r.delete("macros:freeze:data_feed")
        engine.r.delete("macros:freeze:ip_mismatch")
        engine.r.delete("macros:health:core:consecutive_failures")

    # Mock UpstoxDataClient to return our loaded session candles
    def mock_fetch(self, instrument_key=None, symbol=""):
        return candles_by_sym.get(symbol, [])

    UpstoxDataClient.fetch_intraday_candles = mock_fetch

    print(f"\n{'=' * 80}")
    print(f"REPLAYING SESSION: {target_date}")
    print(f"Profile: PIPELINE-EXERCISE (Paper Mode — NOT FOR PERFORMANCE EVALUATION)")
    print(f"Symbols with candles: {list(candles_by_sym.keys())}")
    for sym, c_list in candles_by_sym.items():
        print(f"  {sym}: {len(c_list)} candles (First: {c_list[0].ts}, Last: {c_list[-1].ts})")
    print(f"{'=' * 80}")

    proposals_captured = []
    for strat in engine.strategies:
        orig_gen = strat.generate
        def make_wrapper(s_orig, s_name):
            def wrapper(sym, snapshot, regime):
                p = s_orig(sym, snapshot, regime)
                if p is not None:
                    atr_5m = snapshot.atr_14
                    dist_abs = abs(p.entry_price - p.sl)
                    dist_pct = (dist_abs / p.entry_price) * 100.0 if p.entry_price > 0 else 0.0
                    atr_mult = dist_abs / atr_5m if atr_5m > 0 else 0.0
                    proposals_captured.append({
                        "strategy": s_name,
                        "symbol": sym,
                        "side": p.side,
                        "price": p.entry_price,
                        "sl": p.sl,
                        "tp": p.tp,
                        "dist_abs": round(dist_abs, 2),
                        "dist_pct": round(dist_pct, 3),
                        "atr_5m": round(atr_5m, 2),
                        "atr_mult": round(atr_mult, 2),
                        "regime": regime,
                    })
                return p
            return wrapper
        strat.generate = make_wrapper(orig_gen, strat.name)

    start_t = time.time()
    result = engine.run_cycle()
    duration = time.time() - start_t

    print(f"\nProposals generated for {target_date}: {len(proposals_captured)}")
    if proposals_captured:
        print(f"{'Strategy':<18} | {'Symbol':<6} | {'Side':<4} | {'Price':<8} | {'SL':<8} | {'Stop%':<7} | {'5m ATR':<7} | {'ATR Mult':<8} | {'Regime'}")
        print("-" * 88)
        for p in proposals_captured:
            print(f"{p['strategy']:<18} | {p['symbol']:<6} | {p['side']:<4} | {p['price']:<8.2f} | {p['sl']:<8.2f} | {p['dist_pct']:<6.3f}% | {p['atr_5m']:<7.2f} | {p['atr_mult']:<7.2f}x | {p['regime']}")
    else:
        print("  (No proposals generated — market conditions did not trigger strategy entries)")

    return {
        "date": target_date,
        "candles_count": {sym: len(c) for sym, c in candles_by_sym.items()},
        "proposals": proposals_captured,
        "result": result,
        "duration": duration,
    }


def main():
    print("=" * 80)
    print("PHASE 4 ITEM 10: REPLAY 5 STORED SESSIONS THROUGH RUN_CYCLE")
    print("Profile: PIPELINE-EXERCISE (NOT FOR PERFORMANCE EVALUATION)")
    print("=" * 80)

    all_results = []
    for d in SESSION_DATES:
        res = run_session_replay(d)
        if res:
            all_results.append(res)

    print("\n" + "=" * 80)
    print("5 STORED SESSIONS REPLAY SUMMARY TABLE")
    print("=" * 80)
    print(f"{'Session Date':<12} | {'Symbols (bars)':<30} | {'Status':<8} | {'Proposals':<10} | {'Duration'}")
    print("-" * 80)
    for r in all_results:
        sym_summary = ", ".join(f"{s}:{c}" for s, c in r["candles_count"].items())
        res_dict = r["result"]
        status = res_dict.get("status", "UNKNOWN")
        props = res_dict.get("proposals_generated", 0)
        dur = f"{r['duration']:.2f}s"
        print(f"{r['date']:<12} | {sym_summary:<30} | {status:<8} | {props:<10} | {dur}")
    print("=" * 80)


if __name__ == "__main__":
    main()
