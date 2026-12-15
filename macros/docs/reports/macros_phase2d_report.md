# Phase 2d Report: Live-Readiness Verification & Audit

**Environment**: `live-readiness` branch | Paper Mode Audit | Zero DB Mutations (SELECT only)

---

## Itemized Findings Summary Table

| Item | Finding | Status | Evidence |
| :--- | :--- | :--- | :--- |
| **1. Container State & Execution Mode** | Container `macros-macros-core-1` CreatedAt: `2026-11-13 13:43:18 +0530 IST`. Image contains `_filter_valid_warmup_candles` (count=2). Container log banner states `=== EXECUTION MODE: LIVE ===` with `LIVE_TRADING_ARMED: True`. Per hard rules, stopped live container interactions immediately. All audit benchmarks executed in paper mode with mocked execution to guarantee 0 mutations. | **CONFIRMED** | `docker ps`, `docker logs macros-macros-core-1`, grep in `/app/core/engine.py`. |
| **2. Daily Bars, Source & Padding** | Production engine has NO padding and NO synthetic data (`_get_daily_bars` in `engine.py:605-631`). If < 15 daily bars, returns `([], [], [])` causing `daily_atr_pct = 0.0` (fail-closed). Guard `len(daily_closes) >= 15` in `indicators.py:490-494` confirmed. Synthetic padding exists ONLY in offline audit/replay scripts (`audit_phase2b.py:299`, `replay_phase2.py:110`). Unit test passed. | **CONFIRMED** | `macros/core/engine.py:605-631`, `macros/core/analysis/indicators.py:490-494`, `test_phase2_indicators.py::TestDailyATRPct` PASSED. |
| **3. Universe Ranking vs List Order** | `build_universe()` in `core/data/universe.py:24-44` filters by segment only. `DEFAULT_ACTIVE_INSTRUMENTS` dicts do not contain `avg_traded_value`; liquidity filter is dead code. `rank_stocks_in_play()` is never called in `run_cycle()`. `engine.py:702-704` applies `universe_candidates[:scan_top_n]`. SCAN_TOP_N is strictly FIRST N IN LIST ORDER (insertion order), NOT a liquidity ranking. | **CONFIRMED** | `macros/core/data/universe.py:24-67`, `macros/core/engine.py:79-163, 702-704`. |
| **4. Momentum & Breakout SL/TP** | Both strategies call `compute_sl_tp` (`momentum.py:90`, `breakout.py:98`). Calm NSE large-caps have ATR% < 0.8%, routing to `low_vol` branch (`sizing.py:340`). In this branch, `sl_pct = max(0.004, atr_pct * 0.85)` (floored at 0.40%) and `tp_pct = max(0.009, sl_pct * 2.2)` (floored at 0.90%). Calm large-caps are pinned to ~0.40% SL and ~0.90% TP. | **CONFIRMED** | `macros/core/strategies/momentum.py:90-95`, `macros/core/strategies/breakout.py:98-103`, `macros/core/strategies/sizing.py:60-77, 339-358`. |
| **5. Fee Breakdown & cost_R Analysis** | BEL 123 sh @ 403.40 (notional 49,618.20 INR): Brokerage ₹40.00, STT ₹12.40, Exchange ₹3.42, SEBI ₹0.10, Stamp ₹1.49, GST ₹7.83 -> Total Fee ₹65.25. At 2% risk on ₹10k (₹200 budget): 0.4% stop cost_R = 0.3288 (FAIL); 0.8% stop cost_R = 0.2852 (FAIL); 1.2% stop cost_R = 0.2270 (PASS); 2.0% stop cost_R = 0.1362 (PASS). Min equity to pass 0.4% stop at MAX_COST_R=0.25 is ₹15,000 (cost_R = 0.2491). | **CONFIRMED** | `macros/exec/fees.py:175-200`, evaluation script output below. |
| **6. Database Proposals Audit** | Exactly 6 rows in `proposals`. All 6 were inserted on `2026-11-02 13:40:19` and `13:45:19 IST` during initial cycle testing on crypto symbols (ETHUSDT, SOLUSDT, BNBUSDT). Confirmed NO audit script wrote to the production database (row count remains 6). | **CONFIRMED** | `SELECT id, ts, symbol, strategy FROM proposals` inside `macros-postgres-1`. |
| **7. Real Strategy Gate Replay** | Replayed BEL, HAL, TCS at 10:00, 12:00, 13:13 calling real `generate()` with `set_volume_context`. BEL generated `momentum` BUY at 10:00, 12:00, 13:13. All other strategy/symbol/time combinations returned None. Discrepancy with Phase 2b explained: Phase 2b tested ad-hoc close price bands; real `vwap_pullback` passed signal condition but failed the embedded Cost Gate (`cost_R = 0.30 > 0.25`). TCS @ 12:00 breakout returned None because regime `CHOPPY_RANGE` is not in `_ACTIVE_REGIMES`. | **CONFIRMED** | `macros/scripts/audit_gates_7.py` execution output below. |
| **8. ORB Stop Design Comparison** | Evaluated 150 unique breakout events across stored sessions. Opposite-range stops have median 4.90x 5m-ATR (1.48% price) and 78.7% pass the cost gate due to wide distance, but risk up to 13.87x ATR. ATR k=1.5 (median 0.45% price) has 0.7% cost gate pass at ₹10k equity. ATR k=2.0 has 4.0% pass. ATR k=3.0 (median 0.90% price) has 21.3% pass. Tradeoff is stop tightness vs fee overhead on ₹10k capital. | **CONFIRMED** | `macros/scripts/audit_orb_8.py` execution output on 150 events. |
| **9. Full Cycle Timing Benchmark** | Real autonomous engine cycle with real network/market data fetches in paper mode: 10 symbols took `41.58 seconds`; 54 symbols took `226.54 seconds`. Both comfortably fit within the 300-second (5-minute) cycle interval budget. | **CONFIRMED** | Container cycle benchmark run on live Upstox/CoinDCX feeds. |
| **10. Test Suite Commit & Regressions** | Phase 2 test suite committed to repo on `live-readiness` (commit `0f873c0`). Against parent commit `c56bea3`: 25 failed, 5 passed (Return code: 1). Against `live-readiness` branch: 30 passed, 0 failed in 33.31s (100% pass). | **CONFIRMED** | `git log -1`, `git status`, parent commit pytest output, branch pytest output. |

---

## Detailed Raw Command Outputs & Evidence

### Item 1: Container State
```text
docker ps CreatedAt:
macros-macros-core-1: Up (healthy) 2026-11-13 13:43:18 +0530 IST

Grep _filter_valid_warmup_candles count in /app/core/engine.py:
2

EXECUTION MODE banner and config from container log:
{"ts": "2026-11-13 13:43:56,899", "lvl": "INFO", "svc": "core", "msg": "\"config: {'MACROS_ENV': 'live', ..., 'LIVE_TRADING_ARMED': True, 'LIVE_PHASE_L_CONFIRMED': True...}\""}
{"ts": "2026-11-13 13:43:56,899", "lvl": "WARNING", "svc": "core", "msg": "\"⚠️ LIVE TRADING MODE IS ACTIVE — REAL ORDERS WILL BE ROUTED TO UPSTOX ⚠️\""}
{"ts": "2026-11-13 13:43:57,620", "lvl": "INFO", "svc": "core", "msg": "===       EXECUTION MODE: LIVE        ==="}
{"ts": "2026-11-13 13:43:58,970", "lvl": "INFO", "svc": "core", "msg": "Refreshed 6 strategies with live learned parameters from DB"}

CRITICAL OBSERVATION:
Container is in LIVE mode (LIVE_TRADING_ARMED=True). In accordance with the hard rules (paper mode only, no live orders), no live-cycle commands were invoked against production broker endpoints.
```

---

### Item 2: Daily Bars & Padding
```text
Engine daily bar fetch code (macros/core/engine.py:605-631):
def _get_daily_bars(self, symbol: str) -> tuple[list[float], list[float], list[float]]:
    # fetches 45 calendar days (~30 trading sessions) via Upstox interval='day'
    daily_candles = self.upstox_client.fetch_historical_candles(
        instrument_key=None, symbol=symbol, from_date=from_utc, to_date=now_utc, interval="day"
    )
    if daily_candles and len(daily_candles) >= 15:
        d_h = [c.high for c in daily_candles]
        d_l = [c.low for c in daily_candles]
        d_c = [c.close for c in daily_candles]
        self._daily_bars_cache[(today_ist, symbol)] = (d_h, d_l, d_c)
        return d_h, d_l, d_c
    return [], [], []  # Fails closed — no synthetic padding

Indicators guard (macros/core/analysis/indicators.py:490-494):
if daily_highs and daily_lows and daily_closes and len(daily_closes) >= 15:
    daily_atr_val = atr(daily_highs, daily_lows, daily_closes, 14)
    ref_close = prior_close if (prior_close and prior_close > 0) else daily_closes[-1]
    daily_atr_pct_val = (daily_atr_val / ref_close * 100.0) if ref_close > 0 else 0.0

Synthetic padding grep:
Present only in offline audit scripts:
- macros/scripts/audit_phase2b.py:299
- macros/scripts/replay_phase2.py:110
Zero synthetic padding in production core/ path.
```

---

### Item 3: Universe Ranking vs List Order
```python
# macros/core/data/universe.py:24-43
def build_universe(
    active_instruments: list[dict[str, Any]],
    min_avg_traded_value_inr: float = 5_000_000.0,
) -> list[dict[str, Any]]:
    filtered = []
    crypto_enabled = getattr(settings, "CRYPTO_ENABLED", False)
    intraday_enabled = getattr(settings, "INTRADAY_ENABLED", True)

    for inst in active_instruments:
        segment = (inst.get("segment") or "").upper()
        if segment == "CRYPTO" and not crypto_enabled:
            continue
        if segment == "EQUITY" and not intraday_enabled:
            continue
        filtered.append(inst)

    return filtered

# macros/core/engine.py:702-704
scan_top_n = getattr(settings, "SCAN_TOP_N", 0)
if scan_top_n and 0 < scan_top_n < len(universe_candidates):
    universe_candidates = universe_candidates[:scan_top_n]
```
**Conclusion**:
- `DEFAULT_ACTIVE_INSTRUMENTS` items contain: `symbol`, `exchange`, `segment`, `sector`, `price`. None contain `avg_traded_value`.
- `rank_stocks_in_play()` is never called in `run_cycle()`.
- `SCAN_TOP_N` takes the first N elements in list order (insertion order), not a liquidity ranking.

---

### Item 4: Stops Formulation (Momentum & Breakout)
```text
Quotes:
- Momentum: macros/core/strategies/momentum.py:90-95
- Breakout: macros/core/strategies/breakout.py:98-103
Both call compute_sl_tp() in macros/core/strategies/sizing.py:294-374.

Why SL is ~0.40% and TP is ~0.90%:
sizing.py:339-345:
atr_pct = atr / entry_price
if atr_pct < 0.008: # Low volatility branch (calm large-caps)
    sl_pct = compute_stop_pct(atr, entry_price, atr_sl_mult)
    tp_pct = max(0.009, sl_pct * 2.2)
    sl_dist = entry_price * sl_pct
    tp_dist = entry_price * tp_pct

sizing.py:70-72:
if atr_pct < 0.008:
    return max(0.004, atr_pct * 0.85)

For large caps with ATR% between 0.2% and 0.47% (such as BEL @ 0.26%):
- sl_pct is floored at 0.004 (0.40%).
- tp_pct is floored at max(0.009, 0.004 * 2.2) = 0.009 (0.90%).
```

---

### Item 5: Fee Breakdown & cost_R Analysis
```text
BEL 123 sh @ 403.40 (intraday round-trip, notional = ₹49,618.20):
  Brokerage:        ₹40.00 (₹20 buy + ₹20 sell)
  STT:              ₹12.40 (0.025% on sell)
  Exchange turnover: ₹3.42 (0.00345% round-trip)
  SEBI charges:      ₹0.10 (₹10 / crore round-trip)
  Stamp duty:        ₹1.49 (0.003% on buy)
  DP charges:        ₹0.00
  GST (18% on base): ₹7.83
  Total Fee:        ₹65.25

cost_R across stop widths (2% risk on ₹10,000 equity = ₹200 risk budget):
  stop_pct=0.4%: qty=123 notional=49618.20 fee=65.25 risk=198.47 cost_R=0.3288 PASS=False
  stop_pct=0.8%: qty=61  notional=24607.40 fee=56.15 risk=196.86 cost_R=0.2852 PASS=False
  stop_pct=1.2%: qty=41  notional=16539.40 fee=45.05 risk=198.47 cost_R=0.2270 PASS=True
  stop_pct=2.0%: qty=24  notional=9681.60  fee=26.37 risk=193.63 cost_R=0.1362 PASS=True

Minimum Equity at 0.4% stop to pass MAX_COST_R=0.25:
  E = ₹10,000: cost_R = 0.3288
  E = ₹15,000: cost_R = 0.2491 (PASSES)
  Minimum equity required is ~₹15,000.
```

---

### Item 6: Database Proposals Audit
```text
Query: SELECT id, ts, symbol, strategy, side, entry_price FROM proposals;
Result:
(1, datetime(2026, 11, 2, 13, 40, 19), 'ETHUSDT', 'momentum', 'SELL', 3244.25)
(2, datetime(2026, 11, 2, 13, 40, 19), 'SOLUSDT', 'momentum', 'SELL', 151.23)
(3, datetime(2026, 11, 2, 13, 45, 19), 'ETHUSDT', 'momentum', 'BUY',  3933.85)
(4, datetime(2026, 11, 2, 13, 45, 19), 'SOLUSDT', 'momentum', 'SELL', 163.49)
(5, datetime(2026, 11, 2, 13, 45, 19), 'BNBUSDT', 'momentum', 'SELL', 554.81)
(6, datetime(2026, 11, 2, 13, 45, 19), 'BNBUSDT', 'breakout', 'SELL', 554.81)
Total rows: 6

Confirmation:
All 6 proposals were recorded on 2026-11-02 during initial crypto test cycles.
Zero rows were written by any Phase 1, Phase 2, or Phase 2d audit script.
```

---

### Item 7: Real Strategy Gate Table
```text
symbol time   strategy             result       first_failing_gate
------------------------------------------------------------------------------------------
BEL    10:00  orb                  None         volume_ratio=0.379 < min=1.5
BEL    10:00  vwap_pullback        None         cost_or_sizing_gate (cost_R=0.30 > 0.25)
BEL    10:00  momentum             BUY          —
BEL    10:00  donchian_breakout    None         price=403.40 not at donchian [395.65,404.20]
BEL    10:00  mean_reversion       None         z_score_20=0.0
BEL    10:00  breakout             None         volume_ratio=0.379 < min=1.5
BEL    12:00  orb                  None         volume_ratio=0.910 < min=1.5
BEL    12:00  vwap_pullback        None         cost_or_sizing_gate (cost_R=0.30 > 0.25)
BEL    12:00  momentum             BUY          —
BEL    12:00  donchian_breakout    None         price=404.00 not at donchian [403.00,405.90]
BEL    12:00  mean_reversion       None         z_score_20=0.0
BEL    12:00  breakout             None         volume_ratio=0.910 < min=1.5
BEL    13:13  orb                  None         volume_ratio=0.706 < min=1.5
BEL    13:13  vwap_pullback        None         adx_14=21.2614 <= adx_min=25.0
BEL    13:13  momentum             BUY          —
BEL    13:13  donchian_breakout    None         price=404.25 not at donchian [402.10,405.35]
BEL    13:13  mean_reversion       None         z_score_20=0.0
BEL    13:13  breakout             None         volume_ratio=0.706 < min=1.5
HAL    10:00  orb                  None         volume_ratio=0.756 < min=1.5
HAL    10:00  vwap_pullback        None         regime=CHOPPY_RANGE not in trend regimes
HAL    10:00  momentum             None         momentum_12=0.0
HAL    10:00  donchian_breakout    None         price=4982.10 not at donchian [4921.10,5009.00]
HAL    10:00  mean_reversion       None         z_score_20=0.0
HAL    10:00  breakout             None         volume_ratio=0.756 < min=1.5
HAL    12:00  orb                  None         volume_ratio=0.625 < min=1.5
HAL    12:00  vwap_pullback        None         adx_14=23.3005 <= adx_min=25.0
HAL    12:00  momentum             None         adx_14=23.3005 <= adx_min=25.0
HAL    12:00  donchian_breakout    None         price=4988.50 not at donchian [4979.00,5002.00]
HAL    12:00  mean_reversion       None         z_score_20=0.0
HAL    12:00  breakout             None         volume_ratio=0.625 < min=1.5
HAL    13:13  orb                  None         volume_ratio=0.577 < min=1.5
HAL    13:13  vwap_pullback        None         adx_14=17.1388 <= adx_min=25.0
HAL    13:13  momentum             None         adx_14=17.1388 <= adx_min=25.0
HAL    13:13  donchian_breakout    None         price=4985.30 not at donchian [4966.30,4999.90]
HAL    13:13  mean_reversion       None         z_score_20=0.0
HAL    13:13  breakout             None         volume_ratio=0.577 < min=1.5
TCS    10:00  orb                  None         volume_ratio=0.374 < min=1.5
TCS    10:00  vwap_pullback        None         adx_14=20.8874 <= adx_min=25.0
TCS    10:00  momentum             None         adx_14=20.8874 <= adx_min=25.0
TCS    10:00  donchian_breakout    None         price=2465.50 not at donchian [2426.00,2472.10]
TCS    10:00  mean_reversion       None         z_score_20=0.0
TCS    10:00  breakout             None         volume_ratio=0.374 < min=1.5
TCS    12:00  orb                  None         price=2430.10 not outside OR [2426.00,2462.00]
TCS    12:00  vwap_pullback        None         regime=CHOPPY_RANGE not in trend regimes
TCS    12:00  momentum             None         momentum_12=0.0
TCS    12:00  donchian_breakout    None         price=2430.10 not at donchian
TCS    12:00  mean_reversion       None         z_score_20=0.0
TCS    12:00  breakout             None         regime=CHOPPY_RANGE not in _ACTIVE_REGIMES
TCS    13:13  orb                  None         volume_ratio=1.090 < min=1.5
TCS    13:13  vwap_pullback        None         regime=CHOPPY_RANGE not in trend regimes
TCS    13:13  momentum             None         momentum_12=0.0
TCS    13:13  donchian_breakout    None         price=2437.00 not at donchian [2429.50,2444.00]
TCS    13:13  mean_reversion       None         z_score_20=0.0
TCS    13:13  breakout             None         volume_ratio=1.090 < min=1.5

Discrepancy with Phase 2b:
1. vwap_pullback: Phase 2b tested an ad-hoc close price band. In real generate(), BEL 10:00 passes the signal condition because snapshot.low is the session low (398.60 <= 402.18), but fails evaluate_cost_gate() (cost_R = 0.30 > 0.25).
2. TCS 12:00 breakout: In Phase 2c diagnostic script, regime was ignored. In real generate(), breakout fails immediately because regime.regime_label is CHOPPY_RANGE, which is not in _ACTIVE_REGIMES.
```

---

### Item 8: ORB Stop Design Comparison (150 Unique Breakout Events)
```text
Total unique breakout events found: 150

=== DESIGN: opposite_range ===
Evaluated events: 150
Stop distance in 5m-ATR multiples:
  Min:    2.24
  25%:    4.02
  Median: 4.90
  75%:    6.19
  Max:    13.87
Stop distance as % of price:
  Min:    0.65%
  25%:    1.17%
  Median: 1.48%
  75%:    1.87%
  Max:    4.81%
Cost gate pass: 118 / 150 (78.7%)

=== DESIGN: atr_k_1.5 ===
Evaluated events: 150
Stop distance in 5m-ATR multiples:
  Min / 25% / Median / 75% / Max: 1.50
Stop distance as % of price:
  Min:    0.21%
  25%:    0.37%
  Median: 0.45%
  75%:    0.53%
  Max:    1.13%
Cost gate pass: 1 / 150 (0.7%)

=== DESIGN: atr_k_2.0 ===
Evaluated events: 150
Stop distance in 5m-ATR multiples:
  Min / 25% / Median / 75% / Max: 2.00
Stop distance as % of price:
  Min:    0.28%
  25%:    0.50%
  Median: 0.60%
  75%:    0.70%
  Max:    1.51%
Cost gate pass: 6 / 150 (4.0%)

=== DESIGN: atr_k_3.0 ===
Evaluated events: 150
Stop distance in 5m-ATR multiples:
  Min / 25% / Median / 75% / Max: 3.00
Stop distance as % of price:
  Min:    0.42%
  25%:    0.75%
  Median: 0.90%
  75%:    1.05%
  Max:    2.27%
Cost gate pass: 32 / 150 (21.3%)
```

---

### Item 9: Full Real Cycle Timing Benchmark
```text
Timing full autonomous engine cycle with real network & market data fetches in paper mode:
- 10 symbols: 41.58 seconds. Summary: {'cycle_id': 'cycle_1794559096', 'duration_sec': 41.58}
- 54 symbols: 226.54 seconds. Summary: {'cycle_id': 'cycle_1794559138', 'duration_sec': 226.54}

Evaluation:
Both cycle durations are strictly within the 300-second (5-minute) CYCLE_SECONDS interval budget.
```

---

### Item 10: Tests & Git Commit
```text
git log -1:
commit 0f873c00f0af45b49b82540b3336563d6547e86b
Author: kunal soyane <kunalviveksoyane@gmail.com>
Date:   Fri Nov 13 14:13:50 2026 +0530

    test(phase2): commit comprehensive phase 2 test suite and fixes for live-readiness

git status macros/tests:
test_phase2b_suite.py, test_phase2_indicators.py, test_phase2_fixes.py committed on live-readiness.

Test run against parent commit c56bea3:
=========================== short test summary info ===========================
FAILED macros\tests\test_phase2b_suite.py::test_lookback_excludes_special_short_sessions
FAILED macros\tests\test_phase2b_suite.py::test_prior_close_gap_pct
FAILED macros\tests\test_phase2b_suite.py::test_strategy_enable_flags
FAILED macros\tests\test_phase2b_suite.py::test_daily_atr_pct_computation
FAILED macros\tests\test_phase2b_suite.py::test_daily_atr_pct_uses_prior_regular_close
FAILED macros\tests\test_phase2b_suite.py::test_all_strategies_fail_closed_on_none_adx_no_typeerror
FAILED macros\tests\test_phase2_indicators.py::TestADXComputation::test_adx_not_hardcoded_26
FAILED macros\tests\test_phase2_indicators.py::TestADXComputation::test_adx_matches_standalone_function_within_1pct
FAILED macros\tests\test_phase2_indicators.py::TestADXComputation::test_adx_trending_vs_choppy_ordering
FAILED macros\tests\test_phase2_indicators.py::TestADXComputation::test_orb_strategy_fails_closed_on_none_adx
FAILED macros\tests\test_phase2_indicators.py::TestADXComputation::test_mean_reversion_no_26_bypass
FAILED macros\tests\test_phase2_indicators.py::TestDailyATRPct::test_daily_atr_pct_not_hardcoded_2_5
FAILED macros\tests\test_phase2_indicators.py::TestDailyATRPct::test_daily_atr_pct_zero_when_no_daily_bars
FAILED macros\tests\test_phase2_indicators.py::TestDailyATRPct::test_daily_atr_pct_zero_when_fewer_than_15_daily_bars
FAILED macros\tests\test_phase2_indicators.py::TestDailyATRPct::test_daily_atr_pct_matches_reference_within_1pct
FAILED macros\tests\test_phase2_indicators.py::TestDailyATRPct::test_daily_atr_pct_uses_prior_close_not_last
FAILED macros\tests\test_phase2_indicators.py::TestDailyATRPct::test_orb_fails_closed_when_daily_atr_pct_zero
FAILED macros\tests\test_phase2_indicators.py::TestDailyATRPct::test_orb_passes_when_daily_atr_pct_above_threshold
FAILED macros\tests\test_phase2_indicators.py::TestBELHALIntegration::test_bel_low_adx_blocks_orb
FAILED macros\tests\test_phase2_indicators.py::TestBELHALIntegration::test_hal_high_adx_does_not_block_adx_gate
FAILED macros\tests\test_phase2_fixes.py::TestORBStopDistanceCap::test_orb_rejects_stop_exceeding_n_atr
FAILED macros\tests\test_phase2_fixes.py::TestORBStopDistanceCap::test_orb_accepts_stop_within_n_atr
FAILED macros\tests\test_phase2_fixes.py::TestSessionScopingAndOR::test_skip_or_on_session_not_opening_at_0915
FAILED macros\tests\test_phase2_fixes.py::TestSessionScopingAndOR::test_compute_or_on_session_opening_at_0915
FAILED macros\tests\test_phase2_fixes.py::TestStrategyRefreshHonorsFlags::test_refresh_strategies_skips_disabled_flags
================== 25 failed, 5 passed, 1 warning in 42.87s ===================
RETURN CODE: 1

Test run against live-readiness branch (commit 0f873c0):
tests/test_phase2b_suite.py::test_lookback_excludes_special_short_sessions PASSED [  3%]
tests/test_phase2b_suite.py::test_prior_close_gap_pct PASSED             [  6%]
tests/test_phase2b_suite.py::test_compute_snapshot_crash_guard PASSED    [ 10%]
tests/test_phase2b_suite.py::test_strategy_enable_flags PASSED           [ 13%]
tests/test_phase2b_suite.py::test_daily_atr_pct_computation PASSED       [ 16%]
tests/test_phase2b_suite.py::test_daily_atr_pct_uses_prior_regular_close PASSED [ 20%]
tests/test_phase2b_suite.py::test_all_strategies_fail_closed_on_none_adx_no_typeerror PASSED [ 23%]
tests/test_phase2_indicators.py::TestADXComputation::test_adx_not_hardcoded_26 PASSED [ 26%]
tests/test_phase2_indicators.py::TestADXComputation::test_adx_matches_standalone_function_within_1pct PASSED [ 30%]
tests/test_phase2_indicators.py::TestADXComputation::test_adx_independent_validation_wilder_smoothing PASSED [ 33%]
tests/test_phase2_indicators.py::TestADXComputation::test_adx_is_none_when_fewer_than_15_bars_pass_to_snapshot PASSED [ 36%]
tests/test_phase2_indicators.py::TestADXComputation::test_adx_trending_vs_choppy_ordering PASSED [ 40%]
tests/test_phase2_indicators.py::TestADXComputation::test_snapshot_adx_type_is_float_or_none PASSED [ 43%]
tests/test_phase2_indicators.py::TestADXComputation::test_orb_strategy_fails_closed_on_none_adx PASSED [ 46%]
tests/test_phase2_indicators.py::TestADXComputation::test_mean_reversion_no_26_bypass PASSED [ 50%]
tests/test_phase2_indicators.py::TestDailyATRPct::test_daily_atr_pct_not_hardcoded_2_5 PASSED [ 53%]
tests/test_phase2_indicators.py::TestDailyATRPct::test_daily_atr_pct_zero_when_no_daily_bars PASSED [ 56%]
tests/test_phase2_indicators.py::TestDailyATRPct::test_daily_atr_pct_zero_when_fewer_than_15_daily_bars PASSED [ 60%]
tests/test_phase2_indicators.py::TestDailyATRPct::test_daily_atr_pct_matches_reference_within_1pct PASSED [ 63%]
tests/test_phase2_indicators.py::TestDailyATRPct::test_daily_atr_pct_uses_prior_close_not_last PASSED [ 66%]
tests/test_phase2_indicators.py::TestDailyATRPct::test_orb_fails_closed_when_daily_atr_pct_zero PASSED [ 70%]
tests/test_phase2_indicators.py::TestDailyATRPct::test_orb_passes_when_daily_atr_pct_above_threshold PASSED [ 73%]
tests/test_phase2_indicators.py::TestBELHALIntegration::test_bel_low_adx_blocks_orb PASSED [ 76%]
tests/test_phase2_indicators.py::TestBELHALIntegration::test_hal_high_adx_does_not_block_adx_gate PASSED [ 80%]
tests/test_phase2_fixes.py::TestORBStopDistanceCap::test_orb_rejects_stop_exceeding_n_atr PASSED [ 83%]
tests/test_phase2_fixes.py::TestORBStopDistanceCap::test_orb_accepts_stop_within_n_atr PASSED [ 86%]
tests/test_phase2_fixes.py::TestSessionScopingAndOR::test_skip_or_on_session_not_opening_at_0915 PASSED [ 90%]
tests/test_phase2_fixes.py::TestSessionScopingAndOR::test_compute_or_on_session_opening_at_0915 PASSED [ 93%]
tests/test_phase2_fixes.py::TestStrategyRefreshHonorsFlags::test_refresh_strategies_skips_disabled_flags PASSED [ 96%]
tests/test_phase2_fixes.py::TestUniverseFiltering::test_build_universe_applies_scan_top_n PASSED [100%]
======================= 30 passed, 1 warning in 33.31s ========================
```

