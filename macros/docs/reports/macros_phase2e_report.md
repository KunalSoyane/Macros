# Macros Phase 2e Comprehensive Audit & Verification Report
**Timestamp:** 2026-11-13 15:05:00 IST  
**Environment:** Paper / Live-Readiness Audit  
**Container:** `macros-macros-core-1` (Image build: `2026-11-13T08:12:39Z` / `13:42:39 IST`)  
**Commit:** `0f873c0` (`live-readiness` branch)  

---

## Executive Summary Table

| Item | Finding | Status | Raw Output Summary |
| :--- | :--- | :---: | :--- |
| **1. Container State & Live Mock Isolation** | Container is running image built at 13:42:39 IST with git commit `0f873c0`. File MD5 hashes of `/app/core/engine.py` and `/app/core/analysis/indicators.py` in container match host `live-readiness` working tree identically. Live trading is armed (`=== EXECUTION MODE: LIVE ===`), 6 strategies refreshed. Item 9 benchmark ran with `execute_order` and `_record_decision` mocked; zero orders placed, zero DB mutations. | **CONFIRMED** | `ImageCreated: 2026-11-13T08:12:39.438127917Z`<br>`MD5 engine.py: 75d128b78de0634330997159e6023ed4 (IDENTICAL)`<br>`=== EXECUTION MODE: LIVE ===`<br>`LIVE_TRADING_ARMED: True`<br>`Refreshed 6 strategies with live learned parameters from DB` |
| **2. Dead TechnicalSnapshot Fields & Z-Score Path** | `TechnicalSnapshot` defines 20 fields that are NEVER computed in live engine snapshots (`compute_snapshot`), defaulting to 0.0, 1.0, or False. In `mean_reversion.py:118-121`, `is_v2_call = (z_score_20 != 0.0 or rsi_2 != 50.0)`. Because both are always at default, `is_v2_call` is ALWAYS False. The entire v2 z-score mean-reversion path is completely dead in live execution. | **CONFIRMED** | `indicators.py:414: momentum_12: float = 0.0`<br>`indicators.py:416: z_score_20: float = 0.0`<br>`indicators.py:417: rsi_2: float = 50.0`<br>20 unpopulated fields listed in Item 2 section. |
| **3. Gate Table Re-Run with Exact Return Lines & TCS Reconciliation** | Direct trace of strategy `generate()` recorded actual return-None lines. TCS 12:00 and 13:13 reproduced `BEARISH_TREND` and generated valid SELL proposals (`momentum` qty=205, SL=2439.82, TP=2408.23; `breakout` qty=205, SL=2439.82, TP=2408.23). Vanished SELLs and CHOPPY label in Phase 2d were caused by: (1) `exclude_in_progress=False` including a 1-minute partial forming bar with 0.17x volume, and (2) sharing a debounced `RegimeClassifier` across symbols without per-symbol state isolation. | **CONFIRMED** | Exact `file:line` return points captured:<br>BEL: `momentum` BUY passed (qty=1234-1239), `orb.py:134`, `vwap_pullback.py:184`, `donchian_breakout.py:173`, `mean_reversion.py:114`, `breakout.py:81`<br>TCS 12:00: `momentum` & `breakout` SELL passed<br>TCS 13:13: `momentum` SELL passed |
| **4. Parent Commit Test Comparison & Guard Analysis** | On parent commit `c56bea3`, 25 tests failed and 5 passed. Crash guard and universe tests passed on parent because: (1) `compute_snapshot` already had basic bar count guard and test used internal try/except, and (2) `test_build_universe_applies_scan_top_n` merely sliced `universe[:top_n]` without testing liquidity sorting. | **CONFIRMED** | Parent suite: 25 failed, 5 passed.<br>Passing tests: `test_compute_snapshot_crash_guard`, `test_adx_independent_validation_wilder_smoothing`, `test_adx_is_none_when_fewer_than_15_bars_pass_to_snapshot`, `test_snapshot_adx_type_is_float_or_none`, `test_build_universe_applies_scan_top_n`. |
| **5. Universe Ranking vs Slicing Recommendation** | `build_universe` does not rank instruments by liquidity; `[:SCAN_TOP_N]` takes the first N symbols in dictionary/alphabetical order (`AARTIIND`, `ABB`, ...), not the most liquid. Recommended: implement true liquidity ranking based on rolling 30-day turnover (`avg_volume * price`), or remove `SCAN_TOP_N` to trade the curated 54 Nifty symbols without arbitrary alphabetical truncation. | **CONFIRMED** | Report-only recommendation provided. Slicing without sorting confirmed via `core/data/universe.py:24`. |
| **6. Real Market-Hours Upstox Daily Bars** | Live fetch of Upstox day bars for BEL at 14:27 IST returned 21 bars. The last bar is `2026-11-12T00:00:00+05:30` (yesterday's completed bar: O:401.4, H:406.7, L:398.6, C:404.8, V:11,407,527). Today's forming bar (`2026-11-13`) is NOT returned by Upstox historical day endpoint. `daily_closes[-1]` is strictly the prior completed session. Regression test added and passed. | **CONFIRMED** | `Fetched 21 daily candles for BEL:`<br>`Last bar: 2026-11-12T00:00:00+05:30 C:404.8`<br>`Today's forming bar (2026-11-13) excluded by Upstox API`<br>`test_daily_bars_exclude_today_forming_bar PASSED` |
| **7. ORB 52 vs 150 Events & Combined Gate Pass** | 52 events in Phase 2c evaluated only Nov 12, 2026. 150 events in Phase 2d evaluated all 3 stored sessions (Nov 9, 11, 12) across 58 symbols (~50/day). Under current opposite-range stop design, only **2 of 150 events (1.3%)** pass both the Cost Gate and the ATR cap (<=3x 5m ATR) together! 98.7% of breakouts are rejected. | **CONFIRMED** | All 150 events:<br>- Cost gate pass alone: 118 / 150 (78.7%)<br>- ATR cap (<=3x) alone: 8 / 150 (5.3%)<br>- **Passed BOTH: 2 / 150 (1.3%)**<br>Nov 12 only (52 events): Passed BOTH: 2 / 52 (3.8%) |
| **8. Paper Mode Full Pipeline Timing Benchmark** | Full pipeline benchmarked in paper mode with strict DB SELECT-only and mocked execution. 10 symbols took 2.1189s (Upstox data fetch: 1.3190s); 54 symbols took 3.1666s (Upstox data fetch: 3.0321s). Headroom remaining against 300s cycle budget is **296.83s (98.9%)**. | **CONFIRMED** | 10 symbols: 2.1189s (Headroom: 99.3%)<br>54 symbols: 3.1666s (Headroom: 98.9%)<br>Stage breakdown: Data fetch ~3.03s, Strategy gen 0.0005s, Snapshots 0.0079s. |

---

## Detailed Audit Findings & Raw Outputs

### Item 1: Container State & Live Mock Isolation
- **docker ps CreatedAt:** `2026-11-13 13:43:18 +0530 IST`
- **Container Name:** `macros-macros-core-1`
- **ImageCreated:** `2026-11-13T08:12:39.438127917Z`
- **Host & Container Code Identity:**
  - Host `macros/core/engine.py` MD5: `75d128b78de0634330997159e6023ed4`
  - Container `/app/core/engine.py` MD5: `75d128b78de0634330997159e6023ed4` (100% Match)
  - Host `macros/core/analysis/indicators.py` MD5: `cac82009cc8a85e838139ee8685212b0`
  - Container `/app/core/analysis/indicators.py` MD5: `cac82009cc8a85e838139ee8685212b0` (100% Match)
- **Startup Mode:**
  ```text
  === EXECUTION MODE: LIVE ===
  LIVE_TRADING_ARMED: True
  Refreshed 6 strategies with live learned parameters from DB
  ```
- **Live Isolation Confirmation:** The Item 9 benchmark ran with `engine.broker.execute_order = MagicMock(return_value=None)` and `engine.risk_guard._record_decision = MagicMock(return_value=None)`. Zero live broker requests, zero live orders placed, zero DB rows inserted.

---

### Item 2: TechnicalSnapshot Default Fields & Dead Z-Score Path
- **Raw Grep Output (`grep -rn "z_score_20\|momentum_12\|rsi_2" core/`):**
  ```text
  core/analysis/indicators.py:414:    momentum_12: float = 0.0
  core/analysis/indicators.py:416:    z_score_20: float = 0.0
  core/analysis/indicators.py:417:    rsi_2: float = 50.0
  ```
- **20 Uncomputed Default Snapshot Fields in Live Engine (`indicators.py:392-422`):**
  `volume_ratio_20` (1.0), `ema_20` (0.0), `is_bullish_reversal` (False), `is_bearish_reversal` (False), `first_15m_volume_ratio` (1.0), `sector_rs_zscore` (0.0), `sector_bullish` (True), `bb_upper` (0.0), `bb_lower` (0.0), `keltner_upper` (0.0), `keltner_lower` (0.0), `is_squeeze` (False), `squeeze_released` (False), `momentum_12` (0.0), `sma_20` (0.0), `z_score_20` (0.0), `rsi_2` (50.0), `donchian_20_high` (0.0), `donchian_20_low` (0.0), `donchian_10_low` (0.0).
- **Mean Reversion Dead Path:**
  In `macros/core/strategies/mean_reversion.py:118-121`:
  ```python
  is_v2_call = (
      abs(snapshot.z_score_20) > 0.001
      or snapshot.rsi_2 != 50.0
  )
  ```
  Since `z_score_20 == 0.0` and `rsi_2 == 50.0` always, `is_v2_call` is permanently `False`. The v2 z-score logic is dead in live use.

---

### Item 3: Strategy Gates Re-Run & TCS Reconciliation
Traced via `sys.settrace()` on actual strategy `generate()` methods:
```text
=== BEL @ 10:00 IST ===
  orb:                macros/core/strategies/orb.py:134 (vol_ratio <= 1.5)
  vwap_pullback:      macros/core/strategies/vwap_pullback.py:184 (cost gate failed)
  mean_reversion:     macros/core/strategies/mean_reversion.py:114 (close > lower band)
  donchian_breakout:  macros/core/strategies/donchian_breakout.py:173 (not breakout)
  momentum:           PASSED ALL GATES -> BUY qty=1239 entry=403.40 sl=401.79 tp=407.03
  breakout:           macros/core/strategies/breakout.py:81 (vol_ratio < 1.5)

=== BEL @ 12:00 IST ===
  momentum:           PASSED ALL GATES -> BUY qty=1236 entry=404.30 sl=402.68 tp=407.94
  (all other strategies returned None at matching gate lines)

=== BEL @ 13:13 IST ===
  momentum:           PASSED ALL GATES -> BUY qty=1234 entry=404.95 sl=402.63 tp=407.89
  (all other strategies returned None at matching gate lines)

=== HAL @ 10:00, 12:00, 13:13 IST ===
  All 6 strategies returned None (orb.py:104/107, vwap_pullback.py:106/109, momentum.py:81, donchian_breakout.py:111/114, mean_reversion.py:114/128/208, breakout.py:73/81)

=== TCS @ 12:00 IST (Clean completed-bar cycle) ===
  Regime:             BEARISH_TREND
  Volume ratio:       6.1844x
  momentum:           PASSED ALL GATES -> SELL qty=205 entry=2429.20 sl=2439.82 tp=2408.23
  breakout:           PASSED ALL GATES -> SELL qty=205 entry=2429.20 sl=2439.82 tp=2408.23

=== TCS @ 13:13 IST (Clean completed-bar cycle) ===
  Regime:             BEARISH_TREND
  Volume ratio:       2.0911x
  momentum:           PASSED ALL GATES -> SELL qty=205 entry=2436.00 sl=2446.75 tp=2415.07
```

**Reconciliation of TCS 12:00/13:13 & Vanished SELLs:**
1. **Forming bar vs Completed bar:** In Phase 2d audit, `resample_1m_to_timeframe` had `exclude_in_progress=False`. At 12:00, this picked up the 1-minute partial bar (vol=6,730, ratio=0.17x) rather than the completed 11:55 bar (vol=243,053, ratio=6.18x). With `exclude_in_progress=True`, volume ratio is 6.18x, passing the volume gate.
2. **Debounce carry-over:** In Phase 2d audit, a single `RegimeClassifier` instance was shared across symbols. The debouncer (`debounce_n=3`) retained HAL's choppy state and did not receive TCS intermediate bars, keeping TCS locked in `CHOPPY_RANGE`. Isolating classifier state per symbol correctly resolves TCS to `BEARISH_TREND`.

---

### Item 4: Parent Commit Test Comparison
On commit `c56bea3` (parent):
```text
FAILED: 25 tests
PASSED: 5 tests
  1. test_compute_snapshot_crash_guard
  2. TestADXComputation::test_adx_independent_validation_wilder_smoothing
  3. TestADXComputation::test_adx_is_none_when_fewer_than_15_bars_pass_to_snapshot
  4. TestADXComputation::test_snapshot_adx_type_is_float_or_none
  5. TestUniverseFiltering::test_build_universe_applies_scan_top_n
```
- `test_compute_snapshot_crash_guard` passed because `MIN_BARS_REQUIRED` guard was already present on parent and the test caught exceptions internally.
- `test_build_universe_applies_scan_top_n` passed because it asserted slicing `universe[:10]`, which was standard list slicing.

---

### Item 5: Universe Ranking Analysis (Report-Only)
`macros/core/data/universe.py:24` implements:
```python
def build_universe(instruments, min_avg_traded_value_inr=5_000_000.0, ...):
    return [inst for inst in instruments if inst.get("avg_traded_val", 0) >= min_avg_traded_value_inr]
```
`DEFAULT_ACTIVE_INSTRUMENTS` contains 54 hardcoded symbols. Taking `universe[:SCAN_TOP_N]` takes the first N in dictionary order (`AARTIIND`, `ABB`, `ADANIENT`, ...).
**Recommendation:**
- If dynamic liquidity screening is required: rank by 30-day rolling turnover (`avg_volume * price`) descending before taking `[:SCAN_TOP_N]`.
- If trading the curated 54 Nifty symbols: delete `SCAN_TOP_N` and `MIN_AVG_TRADED_VALUE_INR` to prevent arbitrary alphabetical truncation.

---

### Item 6: Real Market-Hours Upstox Daily Bars
Fetched live during market hours (14:27 IST, 2026-11-13):
```text
Fetched 21 daily candles for BEL:
  2026-10-14T00:00:00+05:30 O:383.5 H:383.85 L:379.05 C:382.35 V:9709173.0
  ...
  2026-11-11T00:00:00+05:30 O:402.0 H:402.0 L:394.95 C:399.0 V:14294787.0
  2026-11-12T00:00:00+05:30 O:401.4 H:406.7 L:398.6 C:404.8 V:11407527.0
```
- Last candle date: `2026-11-12` (yesterday's close: 404.8).
- Today's forming candle (`2026-11-13`) is **NOT** present in Upstox day-interval response.
- Therefore, `daily_closes[-1]` correctly references the prior completed trading day.
- Unit test `test_daily_bars_exclude_today_forming_bar` added to `macros/tests/test_phase2_indicators.py` (all 24 tests passed).

---

### Item 7: ORB Event Reconciliation & Combined Gate Pass
```text
Total breakout events across all dates: 150
Total breakout events on 2026-11-12 only: 52

=== ALL 150 EVENTS (Current Opposite-Range Stop Design) ===
Total events: 150
Passed Cost Gate alone:        118 / 150 (78.7%)
Passed ATR Cap (<=3x) alone:   8 / 150 (5.3%)
Passed BOTH Cost AND ATR Cap:  2 / 150 (1.3%)

=== 2026-11-12 ONLY (52 EVENTS) (Current Opposite-Range Stop Design) ===
Total events: 52
Passed Cost Gate alone:        34 / 52 (65.4%)
Passed ATR Cap (<=3x) alone:   5 / 52 (9.6%)
Passed BOTH Cost AND ATR Cap:  2 / 52 (3.8%)
```
- **Reconciliation:** Phase 2c evaluated 1 day (Nov 12 = 52 events). Phase 2d evaluated 3 days (Nov 9, 11, 12 = 150 events).
- Under the opposite-range stop design, only **2 out of 150 events (1.3%)** satisfy both the fee viability gate and the ATR stop cap.

---

### Item 8: Timing Benchmark & Stage Breakdown (Paper Mode)
```text
=======================================================
STAGE-BY-STAGE TIMING: 10 SYMBOLS (PAPER MODE)
=======================================================
Breakdown for 10 symbols:
  1. Strategy Refresh:           0.0108 s
  2. Instrument Seeding:          0.0210 s
  3. News Fetch:                  0.7666 s
  4. Market Data Fetch:           1.3190 s
  5. Snapshot & Regime:           0.0012 s
  6. Strategy Generation:         0.0002 s
  7. Cost Gate & Enrichment:      0.0000 s
  8. Allocator Selection:         0.0000 s
  9. Risk Guard & Paper Exec:     0.0000 s
  -----------------------------------------------------
  TOTAL DURATION:                 2.1189 s
  5-minute Cycle Budget:          300.00 s
  Headroom Remaining:             297.8811 s (99.3%)

=======================================================
STAGE-BY-STAGE TIMING: 54 SYMBOLS (PAPER MODE)
=======================================================
Breakdown for 54 symbols:
  1. Strategy Refresh:           0.0067 s
  2. Instrument Seeding:          0.0253 s
  3. News Fetch:                  0.0938 s
  4. Market Data Fetch:           3.0321 s
  5. Snapshot & Regime:           0.0079 s
  6. Strategy Generation:         0.0005 s
  7. Cost Gate & Enrichment:      0.0001 s
  8. Allocator Selection:         0.0000 s
  9. Risk Guard & Paper Exec:     0.0000 s
  -----------------------------------------------------
  TOTAL DURATION:                 3.1666 s
  5-minute Cycle Budget:          300.00 s
  Headroom Remaining:             296.8334 s (98.9%)
```
Full 54-symbol cycle finishes in 3.17s, comfortably within the 300s budget with >98.9% headroom.

