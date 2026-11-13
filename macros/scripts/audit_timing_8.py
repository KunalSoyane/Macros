"""
macros/scripts/audit_timing_8.py
Benchmark one cycle in paper mode with stage-by-stage breakdown at 10 and 54 symbols.
Strictly DB SELECT only, execution mocked.
Runs inside container where DB and Redis are networked.
"""

import os
import sys
import time
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

sys.path.insert(0, "/app")

from config import settings
# Force paper mode and disarmed on frozen Pydantic model
object.__setattr__(settings, "MACROS_ENV", "paper")
object.__setattr__(settings, "LIVE_TRADING_ARMED", False)

from core.engine import TradingEngine, DEFAULT_ACTIVE_INSTRUMENTS
from core.data.universe import build_universe
from core.data.resampler import resample_1m_to_timeframe
from core.analysis.indicators import compute_snapshot


def benchmark_pipeline(n_symbols: int):
    print(f"\n=======================================================")
    print(f"STAGE-BY-STAGE TIMING: {n_symbols} SYMBOLS (PAPER MODE)")
    print(f"=======================================================")

    engine = TradingEngine()
    # Mock executions and DB writes (SELECT ONLY)
    engine.broker.execute_order = MagicMock(return_value={"status": "FILLED", "order_id": "mock_timing"})
    engine.risk_guard._record_decision = MagicMock(return_value=None)
    engine.allocator.persist_enrichments = MagicMock(return_value=None)
    engine.allocator.persist_decisions = MagicMock(return_value=None)

    total_start = time.perf_counter()
    timings = {}

    # Stage 1: Strategy Refresh & DB Ingestion
    t0 = time.perf_counter()
    engine.refresh_strategies_from_db()
    timings["1_strategy_refresh"] = time.perf_counter() - t0

    # Stage 2: Instrument Seeding
    t0 = time.perf_counter()
    engine.seed_instruments()
    timings["2_instrument_seeding"] = time.perf_counter() - t0

    # Stage 3: Live News Fetch
    t0 = time.perf_counter()
    try:
        live_news = engine.fetch_live_news()
    except Exception:
        live_news = []
    timings["3_news_fetch"] = time.perf_counter() - t0

    # Universe Selection
    all_active = build_universe(DEFAULT_ACTIVE_INSTRUMENTS)
    target_universe = all_active[:n_symbols]
    symbols = [inst["symbol"] for inst in target_universe]

    # Stage 4: Market Data Fetch (Upstox) & Resampling
    t0 = time.perf_counter()
    market_data = {}
    for sym in symbols:
        try:
            raw = engine.upstox_client.fetch_intraday_candles(symbol=sym)
            res = resample_1m_to_timeframe(raw, timeframe="5m", exclude_in_progress=True)
            market_data[sym] = (raw, res)
        except Exception:
            market_data[sym] = ([], [])
    timings["4_market_data_fetch"] = time.perf_counter() - t0

    # Stage 5: Snapshot Computation & Regime Classification
    t0 = time.perf_counter()
    snapshots = {}
    regimes = {}
    for sym in symbols:
        raw, res = market_data[sym]
        if len(res) >= 15:
            highs = [c.high for c in res]
            lows = [c.low for c in res]
            closes = [c.close for c in res]
            volumes = [c.volume for c in res]
            try:
                snap = compute_snapshot(sym, highs, lows, closes, volumes)
                reg = engine.regime_classifier.classify([snap], symbol=sym)
                snapshots[sym] = snap
                regimes[sym] = reg
            except Exception:
                pass
    timings["5_snapshot_and_regime"] = time.perf_counter() - t0

    # Stage 6: Strategy Generation
    t0 = time.perf_counter()
    raw_proposals = []
    for sym in symbols:
        snap = snapshots.get(sym)
        reg = regimes.get(sym)
        if snap and reg:
            for strat in engine.strategies:
                try:
                    p = strat.generate(sym, snap, reg)
                    if p:
                        raw_proposals.append(p)
                except Exception:
                    pass
    timings["6_strategy_generation"] = time.perf_counter() - t0

    # Stage 7: Cost Gate & LLM Enrichment (Simulated/actual)
    t0 = time.perf_counter()
    cost_passed = []
    from exec.fees import evaluate_cost_gate
    for prop in raw_proposals:
        try:
            gate_res = evaluate_cost_gate(prop.entry_price, prop.sl, prop.tp, product_profile="equity_intraday")
            if gate_res.passed:
                cost_passed.append(prop)
        except Exception:
            pass

    # Enrich candidates
    enriched = []
    for prop in cost_passed[:10]:
        try:
            ep = engine.enricher.enrich(prop, news_items=live_news)
            enriched.append(ep)
        except Exception:
            pass
    timings["7_cost_gate_and_enrichment"] = time.perf_counter() - t0

    # Stage 8: Allocator Selection
    t0 = time.perf_counter()
    allocation = engine.allocator.allocate_enriched(enriched)
    timings["8_allocator_selection"] = time.perf_counter() - t0

    # Stage 9: Risk Guard & Execution (Mocked)
    t0 = time.perf_counter()
    approved = 0
    for prop in allocation.selected:
        dec = engine.risk_guard.evaluate(prop, equity=100000.0)
        if dec.approved:
            engine.broker.execute_order({"symbol": prop.symbol, "qty": prop.requested_qty, "price": prop.entry_price})
            approved += 1
    timings["9_risk_guard_and_execution"] = time.perf_counter() - t0

    total_time = time.perf_counter() - total_start
    timings["total_duration"] = total_time

    print(f"Breakdown for {n_symbols} symbols:")
    print(f"  1. Strategy Refresh:           {timings['1_strategy_refresh']:.4f} s")
    print(f"  2. Instrument Seeding:          {timings['2_instrument_seeding']:.4f} s")
    print(f"  3. News Fetch:                  {timings['3_news_fetch']:.4f} s")
    print(f"  4. Market Data Fetch:           {timings['4_market_data_fetch']:.4f} s")
    print(f"  5. Snapshot & Regime:           {timings['5_snapshot_and_regime']:.4f} s")
    print(f"  6. Strategy Generation:         {timings['6_strategy_generation']:.4f} s")
    print(f"  7. Cost Gate & Enrichment:      {timings['7_cost_gate_and_enrichment']:.4f} s")
    print(f"  8. Allocator Selection:         {timings['8_allocator_selection']:.4f} s")
    print(f"  9. Risk Guard & Paper Exec:     {timings['9_risk_guard_and_execution']:.4f} s")
    print(f"  -----------------------------------------------------")
    print(f"  TOTAL DURATION:                 {total_time:.4f} s")
    print(f"  5-minute Cycle Budget:          300.00 s")
    print(f"  Headroom Remaining:             {300.0 - total_time:.4f} s ({((300.0 - total_time)/300.0)*100:.1f}%)")
    print(f"  Proposals generated:            {len(raw_proposals)}")
    print(f"  Proposals selected:             {len(allocation.selected)}")
    print(f"  Orders approved:                {approved}")

    return timings


if __name__ == "__main__":
    t10 = benchmark_pipeline(10)
    t54 = benchmark_pipeline(54)
