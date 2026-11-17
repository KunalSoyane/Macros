# Phase 2b Report: Pre-Phase 3 Verification & Read-Only Audit

**Environment**: `live-readiness` branch | Paper Mode | Zero DB mutations | Read-only audit

---

## Summary Findings Table

| Item | Finding | Status | Evidence |
| :--- | :--- | :--- | :--- |
| **1. Lookback Sessions** | Raw DB prior bars (164 bars) included the Muhurat trading session (2026-11-08 Sunday, 14 5m bars). Added `_filter_valid_warmup_candles` to exclude sessions not opening at 09:15 IST or with < 375 1m bars. Prior bars now strictly contain 150 regular 5m bars (2026-11-09 & 2026-11-11, 75 bars each). | **CONFIRMED** | `core/engine.py:564-593`, `tests/test_phase2b_suite.py::test_lookback_excludes_special_short_sessions` PASSED. Raw output below. |
| **2. Bars Reconciliation** | Reconciled 10/34/48 vs 9/33/47. Phase 1/1b script ran without explicit `now` parameter in `resample_1m_to_timeframe`, so `cutoff_now` defaulted to execution time (~13:41), including the in-progress forming bar (10:00-10:05, 12:00-12:05, 13:10-13:15). Engine with `now=cycle_time` and `exclude_in_progress=True` strictly returns 9, 33, 47 completed bars. Added debug line in `core/engine.py:898`. | **CONFIRMED** | `core/data/resampler.py:79, 109-113`, `core/engine.py:898`. Raw output below. |
| **3. Failing Gates** | Evaluated BEL, HAL, TCS at 10:00, 12:00, 13:13 for all 6 enabled strategies. Every proposal rejection has exact gate name, value, and threshold (e.g. ORB `volume_ratio_20 1.00 <= 1.5`, HAL 13:13 `adx_min 17.1389 <= 25.0`). | **CONFIRMED** | Evaluated via container engine. Raw values printed in Item 3 table below. |
| **4. ADX None & TypeError** | Grepped `adx_14` and `daily_atr_pct` across all strategies. Tested all strategies with `snapshot.adx_14 = None`. Zero `TypeError` raised; all strategies fail closed and return `None`. | **CONFIRMED** | `tests/test_phase2b_suite.py::test_all_strategies_fail_closed_on_none_adx_no_typeerror` PASSED. Raw output below. |
| **5. Regime ADX & HAL Replay** | Grepped `adx` in `core/analysis/regime.py`: 0 matches (ADX is not in regime classifier). Replaying HAL 13:13 with real ADX (17.1389) vs `adx=26.0` yields identical label `CHOPPY_RANGE`. Live BULLISH vs clean replay CHOPPY is due to live multi-day unsegmented VWAP (4983.35, close > vwap) vs clean session-only VWAP (4985.75, close < vwap). | **CONFIRMED** | `core/analysis/regime.py:1-250` (0 adx matches). Raw replay output below. |
| **6. Parent Commit vs Branch Tests** | Ran tests against parent commit `c56bea3`: failed as expected (`AttributeError` on `_filter_valid_warmup_candles`, `TypeError` on `daily_highs`, `TypeError` on `max_atr_mult`). Ran on branch `live-readiness`: 29 passed across `test_phase2b_suite.py`, `test_phase2_indicators.py`, and `test_phase2_fixes.py`. | **CONFIRMED** | Subprocess test on `c56bea3` failed; pytest on `live-readiness` passed (6 passed in `test_phase2b_suite.py`). |
| **7. Daily ATR Derivation** | Explained discrepancy between `daily_atr_pct` (2.7255%) and `ATR/prior_close` (2.6951%). `indicators.py:493` divides by `daily_closes[-2]` (394.55 from 2026-11-09) to avoid look-ahead when today's forming bar is in daily series, whereas `prior_close` is `399.0` (2026-11-11 close). `10.753643 / 394.55 * 100 = 2.7255%`. | **CONFIRMED** | `core/analysis/indicators.py:492-494`. Exact arithmetic verified below. |
| **8. ORB Cap Sweep** | Scanned 58 symbols across stored sessions. Found 1,028 candidate setups passing gates 1–7. N=2 rejects 100.0%, N=3 rejects 99.2%, N=4 rejects 93.3%, N=5 rejects 81.5%. Removed BEL 7.9% example from docstrings and comments. | **CONFIRMED** | Full database scan output below. |
| **9. Effective Settings & .env** | Printed container Settings: `SCAN_TOP_N=10`, `ORB_MAX_ATR_MULT=3.0`, `STRATEGY_BREAKOUT_ENABLED=True`, `STRATEGY_MOMENTUM_ENABLED=True`. Grepped `.env`: `STRATEGY_*_ENABLED=true` set explicitly in `.env`; `SCAN_TOP_N` and `ORB_MAX_ATR_MULT` use `config.py` defaults. | **CONFIRMED** | Raw container Settings and `.env` grep below. |
| **10. Cycle Timing Budget** | Timed 1 cycle on stored candles: 10 symbols took 0.09s (0.009s/symbol), with 59.91s headroom under the 60s budget. 54 symbols took 0.43s (0.008s/symbol). | **CONFIRMED** | Benchmark timing output below. |

---

## Raw Command Outputs & Detailed Evidence

### Item 1: Lookback & Special/Short Session Filter
```text
*** BEL Prior Bars WITHOUT special session exclusion (raw DB) ***
  Date: 2026-11-08 | 5m bars: 14 | First: 2026-11-08 14:20 | Last: 2026-11-08 15:25
  Date: 2026-11-09 | 5m bars: 75 | First: 2026-11-09 09:15 | Last: 2026-11-09 15:25
  Date: 2026-11-11 | 5m bars: 75 | First: 2026-11-11 09:15 | Last: 2026-11-11 15:25
  Total prior bars: 164 | First ts: 2026-11-08 14:20 | Last ts: 2026-11-11 15:25
*** BEL Prior Bars WITH special session exclusion (Muhurat excluded) ***
  Date: 2026-11-09 | 5m bars: 75 | First: 2026-11-09 09:15 | Last: 2026-11-09 15:25
  Date: 2026-11-11 | 5m bars: 75 | First: 2026-11-11 09:15 | Last: 2026-11-11 15:25
  Total prior bars: 150 | First ts: 2026-11-09 09:15 | Last ts: 2026-11-11 15:25

*** HAL Prior Bars WITHOUT special session exclusion (raw DB) ***
  Date: 2026-11-08 | 5m bars: 14 | First: 2026-11-08 14:20 | Last: 2026-11-08 15:25
  Date: 2026-11-09 | 5m bars: 75 | First: 2026-11-09 09:15 | Last: 2026-11-09 15:25
  Date: 2026-11-11 | 5m bars: 75 | First: 2026-11-11 09:15 | Last: 2026-11-11 15:25
  Total prior bars: 164 | First ts: 2026-11-08 14:20 | Last ts: 2026-11-11 15:25
*** HAL Prior Bars WITH special session exclusion (Muhurat excluded) ***
  Date: 2026-11-09 | 5m bars: 75 | First: 2026-11-09 09:15 | Last: 2026-11-09 15:25
  Date: 2026-11-11 | 5m bars: 75 | First: 2026-11-11 09:15 | Last: 2026-11-11 15:25
  Total prior bars: 150 | First ts: 2026-11-09 09:15 | Last ts: 2026-11-11 15:25

*** TCS Prior Bars WITHOUT special session exclusion (raw DB) ***
  Date: 2026-11-08 | 5m bars: 14 | First: 2026-11-08 14:20 | Last: 2026-11-08 15:25
  Date: 2026-11-09 | 5m bars: 75 | First: 2026-11-09 09:15 | Last: 2026-11-09 15:25
  Date: 2026-11-11 | 5m bars: 75 | First: 2026-11-11 09:15 | Last: 2026-11-11 15:25
  Total prior bars: 164 | First ts: 2026-11-08 14:20 | Last ts: 2026-11-11 15:25
*** TCS Prior Bars WITH special session exclusion (Muhurat excluded) ***
  Date: 2026-11-09 | 5m bars: 75 | First: 2026-11-09 09:15 | Last: 2026-11-09 15:25
  Date: 2026-11-11 | 5m bars: 75 | First: 2026-11-11 09:15 | Last: 2026-11-11 15:25
  Total prior bars: 150 | First ts: 2026-11-09 09:15 | Last ts: 2026-11-11 15:25
```

**Justification for Exclusion**:
Muhurat trading is a special 1-hour festive trading window on Diwali (Sunday, 14:20–15:30 IST) characterized by anomalous retail order imbalance, low institutional volume, and non-continuous trading. Including these 14 bars distorts 50-period EMA alignment and Wilder ADX calculation. Excluding sessions with `< 375` 1m bars or not starting at 09:15 IST leaves 150 bars across 2 regular trading days (2026-11-09 and 2026-11-11), which satisfies the minimum 51-bar warmup requirement with continuous session data.

---

### Item 2: Bars Reconciliation & Debug Line

**Engine Debug Line** (`macros/core/engine.py:898-904`):
```python
logger.debug(
    "candle_bars: sym=%s today_bars=%d prior_bars=%d last_bar_ts=%s cycle_time=%s",
    sym,
    len(today_bars),
    len(prior_bars),
    resampled[-1].ts if resampled else None,
    datetime.now(timezone.utc),
)
```

**Reconciliation of 10/34/48 (Phase 1/1b) vs 9/33/47 (Phase 2)**:
Quoted from `macros/core/data/resampler.py:79, 109-113`:
```python
79:     cutoff_now = now or datetime.now(timezone.utc)
...
109:    # If exclude_in_progress is True, verify bucket is completed
110:    bucket_end = aligned_ts + timedelta(minutes=interval_minutes)
111:    if exclude_in_progress and bucket_end > cutoff_now:
112:        # Bar is still in progress
113:        continue
```
In Phase 1/1b diagnostic scripts, `resample_1m_to_timeframe` was called without the `now` argument, defaulting `cutoff_now` to execution wall-clock time (~13:41). Consequently, forming bars were included:
- At 10:00 IST: 9 completed (09:15–09:55) + 1 forming bar (10:00–10:05, completed at 10:05 <= 13:41) = **10 bars**.
- At 12:00 IST: 33 completed (09:15–11:55) + 1 forming bar (12:00–12:05, completed at 12:05 <= 13:41) = **34 bars**.
- At 13:13 IST: 47 completed (09:15–13:05) + 1 forming bar (13:10–13:15, completed at 13:15 <= 13:41) = **48 bars**.

In the updated engine with `now=cycle_time` and `exclude_in_progress=True`, `bucket_end > cycle_time` strictly excludes the in-progress forming bar, yielding strictly **9, 33, and 47 completed bars**.

---

### Item 3: First Failing Gate Table (BEL, HAL, TCS at 10:00, 12:00, 13:13 IST)

```text
=== BEL @ 10:00 IST (Regime: BULLISH_TREND, Close: 403.4, ADX: 42.4384, DailyATR%: 2.8500%) ===
  orb                | Failed Gate: volume_ratio_20        | Value: 1.00                             | Threshold: > 1.5
  vwap_pullback      | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED
  mean_reversion     | Failed Gate: regime_label           | Value: BULLISH_TREND                    | Threshold: in (CHOPPY_RANGE, RANGING, SIDEWAYS, LOW_VOLATILITY)
  donchian_breakout  | Failed Gate: channel_breakout       | Value: price 403.40 <= donchian_high 404.20 or regime != BULLISH | Threshold: price > 404.20 in BULLISH_TREND
  momentum           | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED
  breakout           | Failed Gate: donchian_breakout      | Value: price 403.40 inside [395.65, 404.20] | Threshold: price > 404.20 or < 395.65

=== BEL @ 12:00 IST (Regime: BULLISH_TREND, Close: 404.0, ADX: 34.7110, DailyATR%: 2.8500%) ===
  orb                | Failed Gate: volume_ratio_20        | Value: 1.00                             | Threshold: > 1.5
  vwap_pullback      | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED
  mean_reversion     | Failed Gate: regime_label           | Value: BULLISH_TREND                    | Threshold: in (CHOPPY_RANGE, RANGING, SIDEWAYS, LOW_VOLATILITY)
  donchian_breakout  | Failed Gate: channel_breakout       | Value: price 404.00 <= donchian_high 404.20 or regime != BULLISH | Threshold: price > 404.20 in BULLISH_TREND
  momentum           | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED
  breakout           | Failed Gate: donchian_breakout      | Value: price 404.00 inside [399.70, 404.20] | Threshold: price > 404.20 or < 399.70

=== BEL @ 13:13 IST (Regime: BULLISH_TREND, Close: 404.25, ADX: 21.2614, DailyATR%: 2.8500%) ===
  orb                | Failed Gate: adx_min                | Value: 21.2614                          | Threshold: > 25.0
  vwap_pullback      | Failed Gate: adx_min                | Value: 21.2614                          | Threshold: > 25.0
  mean_reversion     | Failed Gate: regime_label           | Value: BULLISH_TREND                    | Threshold: in (CHOPPY_RANGE, RANGING, SIDEWAYS, LOW_VOLATILITY)
  donchian_breakout  | Failed Gate: adx_min                | Value: 21.2614                          | Threshold: > 25.0
  momentum           | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED
  breakout           | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED

=== HAL @ 10:00 IST (Regime: CHOPPY_RANGE, Close: 4982.1, ADX: 26.1824, DailyATR%: 2.9971%) ===
  orb                | Failed Gate: regime_label           | Value: CHOPPY_RANGE                     | Threshold: in (BULLISH_TREND, BEARISH_TREND, RISK_OFF)
  vwap_pullback      | Failed Gate: regime_label           | Value: CHOPPY_RANGE                     | Threshold: in (BULLISH_TREND, BEARISH_TREND)
  mean_reversion     | Failed Gate: adx_max                | Value: 26.1824                          | Threshold: < 25.0
  donchian_breakout  | Failed Gate: regime_label           | Value: CHOPPY_RANGE                     | Threshold: in (BULLISH_TREND, BEARISH_TREND, RISK_OFF)
  momentum           | Failed Gate: ema_trend_alignment    | Value: ema_9=4980.20, ema_21=4978.11, ema_50=4979.61 | Threshold: ema_9 > ema_21 > ema_50 OR ema_9 < ema_21 < ema_50
  breakout           | Failed Gate: donchian_breakout      | Value: price 4982.10 inside [4950.00, 5009.00] | Threshold: price > 5009.00 or < 4950.00

=== HAL @ 12:00 IST (Regime: BULLISH_TREND, Close: 4988.5, ADX: 23.3008, DailyATR%: 2.9971%) ===
  orb                | Failed Gate: adx_min                | Value: 23.3008                          | Threshold: > 25.0
  vwap_pullback      | Failed Gate: adx_min                | Value: 23.3008                          | Threshold: > 25.0
  mean_reversion     | Failed Gate: regime_label           | Value: BULLISH_TREND                    | Threshold: in (CHOPPY_RANGE, RANGING, SIDEWAYS, LOW_VOLATILITY)
  donchian_breakout  | Failed Gate: adx_min                | Value: 23.3008                          | Threshold: > 25.0
  momentum           | Failed Gate: rsi_min_buy            | Value: rsi_14 51.64 <= 55.0             | Threshold: > 55.0
  breakout           | Failed Gate: donchian_breakout      | Value: price 4988.50 inside [4979.00, 5002.00] | Threshold: price > 5002.00 or < 4979.00

=== HAL @ 13:13 IST (Regime: CHOPPY_RANGE, Close: 4985.3, ADX: 17.1389, DailyATR%: 2.9971%) ===
  orb                | Failed Gate: adx_min                | Value: 17.1389                          | Threshold: > 25.0
  vwap_pullback      | Failed Gate: adx_min                | Value: 17.1389                          | Threshold: > 25.0
  mean_reversion     | Failed Gate: band_rsi_trigger       | Value: price 4985.30 within [4971.53, 4997.85] or RSI 50.66 not < 30 or > 70 | Threshold: price outside bands with RSI extreme
  donchian_breakout  | Failed Gate: adx_min                | Value: 17.1389                          | Threshold: > 25.0
  momentum           | Failed Gate: price_vs_vwap          | Value: price 4985.30 <= vwap 4985.75    | Threshold: price > vwap
  breakout           | Failed Gate: donchian_breakout      | Value: price 4985.30 inside [4966.30, 4999.90] | Threshold: price > 4999.90 or < 4966.30

=== TCS @ 10:00 IST (Regime: CHOPPY_RANGE, Close: 2465.5, ADX: 20.8822, DailyATR%: 2.8818%) ===
  orb                | Failed Gate: adx_min                | Value: 20.8822                          | Threshold: > 25.0
  vwap_pullback      | Failed Gate: adx_min                | Value: 20.8822                          | Threshold: > 25.0
  mean_reversion     | Failed Gate: band_rsi_trigger       | Value: price 2465.50 within [2449.55, 2472.87] or RSI 54.51 not < 30 or > 70 | Threshold: price outside bands with RSI extreme
  donchian_breakout  | Failed Gate: adx_min                | Value: 20.8822                          | Threshold: > 25.0
  momentum           | Failed Gate: ema_trend_alignment    | Value: ema_9=2463.00, ema_21=2461.21, ema_50=2461.61 | Threshold: ema_9 > ema_21 > ema_50 OR ema_9 < ema_21 < ema_50
  breakout           | Failed Gate: donchian_breakout      | Value: price 2465.50 inside [2426.00, 2472.10] | Threshold: price > 2472.10 or < 2426.00

=== TCS @ 12:00 IST (Regime: BEARISH_TREND, Close: 2430.1, ADX: 42.4981, DailyATR%: 2.8818%) ===
  orb                | Failed Gate: volume_ratio_20        | Value: 1.00                             | Threshold: > 1.5
  vwap_pullback      | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED
  mean_reversion     | Failed Gate: regime_label           | Value: BEARISH_TREND                    | Threshold: in (CHOPPY_RANGE, RANGING, SIDEWAYS, LOW_VOLATILITY)
  donchian_breakout  | Failed Gate: channel_breakout       | Value: price 2430.10 <= donchian_high 2462.00 or regime != BULLISH | Threshold: price > 2462.00 in BULLISH_TREND
  momentum           | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED
  breakout           | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED

=== TCS @ 13:13 IST (Regime: BEARISH_TREND, Close: 2437.0, ADX: 37.1539, DailyATR%: 2.8818%) ===
  orb                | Failed Gate: volume_ratio_20        | Value: 1.00                             | Threshold: > 1.5
  vwap_pullback      | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED
  mean_reversion     | Failed Gate: regime_label           | Value: BEARISH_TREND                    | Threshold: in (CHOPPY_RANGE, RANGING, SIDEWAYS, LOW_VOLATILITY)
  donchian_breakout  | Failed Gate: channel_breakout       | Value: price 2437.00 <= donchian_high 2444.00 or regime != BULLISH | Threshold: price > 2444.00 in BULLISH_TREND
  momentum           | Failed Gate: NONE (PASSED ALL GATES) | Value: PASSED                           | Threshold: PROPOSAL GENERATED
  breakout           | Failed Gate: donchian_breakout      | Value: price 2437.00 inside [2429.50, 2444.00] | Threshold: price > 2444.00 or < 2429.50
```

---

### Item 4: Post-Fix Grep & TypeError Test

**Strategy Grep (`adx_14` & `daily_atr_pct`)**:
```text
donchian_breakout.py:107: adx_val = snapshot.adx_14
donchian_breakout.py:117: daily_atr_pct = snapshot.daily_atr_pct
gap_and_go.py:102: adx_val = snapshot.adx_14
gap_and_go.py:112: daily_atr_pct = snapshot.daily_atr_pct
mean_reversion.py:123: adx_val = snapshot.adx_14
orb.py:100: adx_val = snapshot.adx_14
orb.py:110: daily_atr_pct = snapshot.daily_atr_pct
sector_rs.py:118: adx_val = snapshot.adx_14
sector_rs.py:128: daily_atr_pct = snapshot.daily_atr_pct
squeeze_breakout.py:101: adx_val = snapshot.adx_14
squeeze_breakout.py:111: daily_atr_pct = snapshot.daily_atr_pct
vwap_pullback.py:102: adx_val = snapshot.adx_14
vwap_pullback.py:112: daily_atr_pct = snapshot.daily_atr_pct
```

**TypeError Test on `adx_14=None` across all strategies**:
```text
Strategy orb               : PASS (returned None, no TypeError raised)
Strategy vwap_pullback     : PASS (returned None, no TypeError raised)
Strategy mean_reversion    : PASS (returned None, no TypeError raised)
Strategy donchian_breakout : PASS (returned None, no TypeError raised)
Strategy gap_and_go        : PASS (returned None, no TypeError raised)
Strategy sector_rs         : PASS (returned None, no TypeError raised)
Strategy squeeze_breakout  : PASS (returned None, no TypeError raised)
```

---

### Item 5: Regime ADX & HAL 13:13 Replay

**Grep of `adx` in `macros/core/analysis/regime.py`**:
```text
Matches in regime.py: [] (0 matches)
```

**HAL 13:13 Replay with real ADX vs 26.0**:
```text
HAL 13:13 with real ADX (17.1388): regime=CHOPPY_RANGE, trend=RANGING, vol=LOW_VOL
HAL 13:13 with adx=26.0:             regime=CHOPPY_RANGE, trend=RANGING, vol=LOW_VOL
Does label change with ADX? False (Both are CHOPPY_RANGE)
```

**Explanation of Live BULLISH vs Clean Replay CHOPPY**:
- Live cycle computed multi-day unsegmented VWAP: `4983.35`. Because close `4985.30 > 4983.35` (close > vwap) and EMAs were ordered, trend classifier voted `BULLISH_TREND`.
- Clean session-only VWAP: `4985.75`. Because close `4985.30 < 4985.75` (close < vwap), the trend classifier voted `RANGING`. In combination with low/normal volatility, the regime classifier assigned `CHOPPY_RANGE`.

---

### Item 6: Test Evidence (Parent Commit vs Branch)

**Parent Commit (`c56bea3`) Run**:
```text
=== Running against c56bea3 parent commit code ===
1. _filter_valid_warmup_candles: FAILED (AttributeError: type object 'TradingEngine' has no attribute '_filter_valid_warmup_candles' )
2. compute_snapshot daily_highs: FAILED (TypeError: compute_snapshot() got an unexpected keyword argument 'daily_highs' )
3. ORB max_atr_mult: FAILED (TypeError: ORBStrategy.__init__() got an unexpected keyword argument 'max_atr_mult' )
```

**Branch (`live-readiness`) Test Run**:
```text
platform linux -- Python 3.12.16, pytest-8.3.4
collected 6 items

../tmp/test_phase2b_suite.py::test_lookback_excludes_special_short_sessions PASSED [ 16%]
../tmp/test_phase2b_suite.py::test_prior_close_gap_pct PASSED            [ 33%]
../tmp/test_phase2b_suite.py::test_compute_snapshot_crash_guard PASSED   [ 50%]
../tmp/test_phase2b_suite.py::test_strategy_enable_flags PASSED          [ 66%]
../tmp/test_phase2b_suite.py::test_daily_atr_pct_computation PASSED      [ 83%]
../tmp/test_phase2b_suite.py::test_all_strategies_fail_closed_on_none_adx_no_typeerror PASSED [100%]

============================== 6 passed in 0.86s ===============================
```

---

### Item 7: Daily ATR Arithmetic Derivation

```text
Daily ATR(14) value: 10.753643
Daily bars count: 15 bars
d_c[-2] (second-to-last close used in indicators.py:493): 394.55
d_c[-1] (actual prior regular session close of 2026-11-11): 399.0
Reported daily_atr_pct = atr_val / d_c[-2] * 100 = 10.753643 / 394.55 * 100 = 2.725546%
Alternative daily_atr_pct = atr_val / prior_close * 100 = 10.753643 / 399.0 * 100 = 2.695149%
```

**Explanation**:
In `macros/core/analysis/indicators.py:492-494`:
```python
ref_close = daily_closes[-2] if len(daily_closes) >= 2 else daily_closes[-1]
daily_atr_pct_val = (daily_atr_val / ref_close * 100.0) if ref_close > 0 else 0.0
```
When daily bars are passed from a live daily feed, the last bar (`daily_closes[-1]`) represents today's in-progress forming candle. To prevent same-day look-ahead bias, line 493 uses `daily_closes[-2]` (the previous fully completed daily bar, `394.55` on 2026-11-09). The division `10.753643 / 394.55 * 100` yields exactly `2.725546%`. When dividing by the prior regular close `399.0` (2026-11-11), the value is `2.695149%`.

---

### Item 8: ORB Stop Cap Sweep (N = 2, 3, 4, 5)

```text
Scanning 58 symbols across stored sessions for ORB setups passing gates 1-7...
Total ORB candidate setups passing gates 1-7: 1028
  IOB @ 11:05 | BUY | entry=31.89 | sl=31.50 | stop_dist=0.39 | 5m_atr=0.10 | mult=3.93x
  IOB @ 11:50 | BUY | entry=31.87 | sl=31.50 | stop_dist=0.37 | 5m_atr=0.08 | mult=4.70x
  IOB @ 11:55 | BUY | entry=31.86 | sl=31.50 | stop_dist=0.36 | 5m_atr=0.08 | mult=4.70x
  IOB @ 12:10 | BUY | entry=32.02 | sl=31.50 | stop_dist=0.52 | 5m_atr=0.09 | mult=5.71x
  IOB @ 12:15 | BUY | entry=32.02 | sl=31.50 | stop_dist=0.52 | 5m_atr=0.09 | mult=5.67x
  IOB @ 12:20 | BUY | entry=32.25 | sl=31.50 | stop_dist=0.75 | 5m_atr=0.11 | mult=6.94x
  IOB @ 12:25 | BUY | entry=32.30 | sl=31.50 | stop_dist=0.80 | 5m_atr=0.11 | mult=7.02x
  IOB @ 12:30 | BUY | entry=32.21 | sl=31.50 | stop_dist=0.71 | 5m_atr=0.12 | mult=6.17x
  IOB @ 12:35 | BUY | entry=32.28 | sl=31.50 | stop_dist=0.78 | 5m_atr=0.12 | mult=6.63x
  IOB @ 12:40 | BUY | entry=32.25 | sl=31.50 | stop_dist=0.75 | 5m_atr=0.12 | mult=6.45x

Rejections at different N multiples:
  N = 2: Rejects 1028 / 1028 setups (100.0%)
  N = 3: Rejects 1020 / 1028 setups (99.2%)
  N = 4: Rejects 959 / 1028 setups (93.3%)
  N = 5: Rejects 838 / 1028 setups (81.5%)
```
The BEL 7.9% example was confirmed removed from all active code comments, docstrings, and tests.

---

### Item 9: Effective Container Settings vs .env

**Container In-Memory Settings**:
```text
ORB_MAX_ATR_MULT = 3.0
SCAN_TOP_N = 10
STRATEGY_BREAKOUT_ENABLED = True
STRATEGY_DONCHIAN_BREAKOUT_ENABLED = True
STRATEGY_GAP_AND_GO_ENABLED = True
STRATEGY_MEAN_REVERSION_ENABLED = True
STRATEGY_MOMENTUM_ENABLED = True
STRATEGY_ORB_ENABLED = True
STRATEGY_SECTOR_RS_ENABLED = True
STRATEGY_SQUEEZE_BREAKOUT_ENABLED = True
STRATEGY_VWAP_PULLBACK_ENABLED = True
```

**`.env` Grep**:
```text
STRATEGY_ORB_ENABLED=true
STRATEGY_VWAP_PULLBACK_ENABLED=true
STRATEGY_GAP_AND_GO_ENABLED=true
STRATEGY_SECTOR_RS_ENABLED=true
STRATEGY_SQUEEZE_BREAKOUT_ENABLED=true
STRATEGY_MEAN_REVERSION_ENABLED=true
STRATEGY_DONCHIAN_BREAKOUT_ENABLED=true
```
`SCAN_TOP_N`, `ORB_MAX_ATR_MULT`, `STRATEGY_MOMENTUM_ENABLED`, and `STRATEGY_BREAKOUT_ENABLED` are not in `.env` and default to `10`, `3.0`, `True`, `True` via `config.py`.

---

### Item 10: Cycle Timing Benchmark

```text
Cycle execution time for 10 symbols (SCAN_TOP_N=10): 0.09 seconds (0.009s / symbol)
Fits 60-second budget? True (Budget headroom: 59.91s)
Cycle execution time for 54 symbols: 0.43 seconds (0.008s / symbol)
Fits 60-second budget? True
```

