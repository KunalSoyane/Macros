# Macros Phase 4h Audit Report

**Date:** 2026-11-26 (IST)  
**Branch:** `live-readiness`  
**Mode:** Paper only (`MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false`)  

---

## Executive Summary Table

| Item | Finding | Status | Raw Output (Summary) |
| :--- | :--- | :--- | :--- |
| **1. Rebuild images from HEAD** | All 8 images rebuilt with `GIT_SHA=724ea7acd0914c0a12e8dc51a0901a3b7f309a52` (`HEAD` at drill start) and recreated. All 8 `build.git-sha` labels match `HEAD`; `EXECUTION MODE: PAPER` logged; all 8 services print `redis OK <service>` via their own app clients (`login.upstox_login.get_redis_client` / `dashboard.app.get_redis_client`). | **CONFIRMED** | `HEAD: 724ea7acd0914c0a12e8dc51a0901a3b7f309a52`, 8/8 `build.git-sha` match, `EXECUTION MODE: PAPER` in `core` & `exec`, 8/8 `redis OK` |
| **2. Full test suite on HEAD** | Full pytest suite passed with **0 failures** (`677 passed, 27 skipped, 6 warnings in 612.35s` with Docker stopped; `test_core_env_variable_absent_in_container` passes once Docker is up, leaving 26 skips: 22 DB unavailable on host, 3 Redis unavailable on host, 1 `async def` without `pytest-asyncio`). | **CONFIRMED** | `677 passed, 27 skipped, 6 warnings in 612.35s`; skip audit: `46 passed, 26 skipped` |
| **3. Replay realism audit** | **REFUTED** Phase 4g inflated returns (+7,072 on 11-23). Two look-ahead/fill biases found in `run_phase4g_replay.py`: (a) `c.ts <= cur_t` without `now=cur_t` leaked in-progress `cur_t` 1m bar; (b) entry used signal-bar close instead of next 5m bar open + 0.05% slippage. Fixed in `scripts/run_phase4h_replay.py` with SL-first same-bar rule, 15:20 squareoff, and `FeeBreakdown.total_fee`. Results at both **10k** (`N=5`, `-0.652R`, 95% CI `[-1.940R, +0.635R]`) and **25k** (`N=87`, `+0.023R`, 95% CI `[-0.287R, +0.333R]`) are **WITHIN NOISE** (0 inside 95% CI). | **CONFIRMED** (4g returns **REFUTED** as look-ahead biased) | `10k: N=5, WR=20.0%, Exp=-0.652R, Net=-640.43`; `25k: N=87, WR=46.0%, Exp=+0.023R, PF=1.01, Net=+285.82` |
| **4. Config drift & startup guard** | Extended `macros-core` in `docker-compose.yml` to pass `LIVE_PHASE_L_CONFIRMED`, `INTRADAY_ENABLED`, `CRYPTO_ENABLED`, `ENTRY_CUTOFF_IST`, `INTRADAY_SQUAREOFF_IST`, `POSITION_IDLE_CUTOFF_IST`. Added `validate_required_startup_env()` in `config.py` (wired into `core/main.py`, `exec/main.py`, `risk_guard/main.py`, `core/learner/main.py`) to fail fast on missing required vars. All 8 running containers match 100% across all 23 drift fields. | **CONFIRMED** | `6 passed` (`tests/test_phase4h_config_drift.py` + `tests/test_phase4g_tier0.py`); 8/8 containers identical |
| **5. Watchdog kill-redis drill** | Real `docker stop macros-redis-1` (95s) -> `docker start`: logged `[CRITICAL] watchdog cannot read Redis` twice during outage (backoff `30s` -> `60s`), zero crashes/restarts, recovered to `[HEALTHY] Heartbeat OK (age: 115.8s)`. Confirmed `"Heartbeat written"` INFO volume was `2/min = 120 lines/hr`; lowered `exec/position_manager.py:395` to `log.debug(...)`. | **CONFIRMED** | `Heartbeat written lines: 21 (120/hr)` -> lowered to `DEBUG`; drill timestamps `02:36:28` -> `02:37:01` -> `02:38:03` |
| **6. Secrets `git-filter-repo` (clone)** | Ran `git-filter-repo` on local clone `C:\tmp\macros_clone_for_filter` (no force-push to `live-readiness`). Scrubbed old Redis credential across all commits. | **CONFIRMED** | Before: 15 commit:file hits across 12 commits; After: `0 hits across all commits` |
| **7. Mutation testing (≥40 mutants)** | Ran 45 targeted mutants (9 each across `guard.py`, `killswitch.py`, `position_manager.py`, `paper_broker.py`, `caps.py`) via `scripts/run_phase4h_mutants.py`. **17/45 KILLED (37.8%), 28 SURVIVED** (1 equivalent mutant `M6`; 27 non-equivalent gaps/host-DB-Redis skips). | **CONFIRMED** | `17/45 KILLED (37.8%), 28 SURVIVED` |
| **8. Equity decision table (10k vs 25k)** | Computed expected trades/day, fee drag in R, and scaled limits from realistic replay (`run_phase4h_replay.py`). 10k blocks 99.89% of evaluations at `fee_R <= 0.25` (0.83 trades/day); 25k passes 100% (14.50 trades/day, `0.185R` avg fee drag). | **CONFIRMED** | `10k: 0.83 trades/day, 0.206R fee`; `25k: 14.50 trades/day, 0.185R fee` |

---

## Detailed Evidence & Raw Outputs

### Item 1 — Rebuild All Images from HEAD (`f6cd019` parent `724ea7a`)

```text
HEAD: 724ea7acd0914c0a12e8dc51a0901a3b7f309a52
/macros-macros-core-1 | 724ea7acd0914c0a12e8dc51a0901a3b7f309a52
/macros-macros-exec-1 | 724ea7acd0914c0a12e8dc51a0901a3b7f309a52
/macros-dashboard-1 | 724ea7acd0914c0a12e8dc51a0901a3b7f309a52
/macros-upstox-token-refresh-1 | 724ea7acd0914c0a12e8dc51a0901a3b7f309a52
/macros-macros-learner-1 | 724ea7acd0914c0a12e8dc51a0901a3b7f309a52
/macros-risk-guard-1 | 724ea7acd0914c0a12e8dc51a0901a3b7f309a52
/macros-exec-watchdog-1 | 724ea7acd0914c0a12e8dc51a0901a3b7f309a52
/macros-upstox-ip-cron-1 | 724ea7acd0914c0a12e8dc51a0901a3b7f309a52

{"ts": "2026-11-26 07:56:07,219", "lvl": "INFO", "svc": "core", "msg": "===       EXECUTION MODE: PAPER       ==="}
{"ts": "2026-11-26 07:56:07,315", "lvl": "INFO", "svc": "exec", "msg": "===       EXECUTION MODE: PAPER       ==="}

redis OK macros-core
redis OK macros-exec
redis OK exec-watchdog
redis OK risk-guard
redis OK macros-learner
redis OK dashboard
redis OK upstox-token-refresh
redis OK upstox-ip-cron
```

---

### Item 2 — Full Test Suite on HEAD

- **Full suite command:** `python -m pytest --tb=short --no-cov -q`
- **Result:** `677 passed, 27 skipped, 6 warnings in 612.35s (0:10:12)` (0 failures).
- **Skip audit (`python -m pytest tests/test_data_persistence_and_learner.py tests/test_phase1_data.py tests/test_phase2_safety.py tests/test_phase7_backtest.py tests/test_phase8_learner.py tests/test_phase_b_execution_risk.py -rs --no-cov -q`):** `46 passed, 26 skipped, 5 warnings in 34.67s`. (The 27th skip in the baseline run was `tests/test_phase2_safety.py:292` while Docker was stopped; once Docker started, it passed.)

```text
SKIPPED [1] tests\test_data_persistence_and_learner.py:62: PostgreSQL database unavailable in current environment
SKIPPED [1] tests\test_data_persistence_and_learner.py:144: PostgreSQL database unavailable in current environment
SKIPPED [1] tests\test_data_persistence_and_learner.py:188: PostgreSQL database unavailable in current environment
SKIPPED [1] tests\test_data_persistence_and_learner.py:214: PostgreSQL database unavailable in current environment
SKIPPED [1] tests\test_data_persistence_and_learner.py:243: PostgreSQL database unavailable in current environment
SKIPPED [1] _pytest\python.py:149: async def function and no async plugin installed (test_data_persistence_and_learner.py::test_missing_data_records_error_and_alerts)
SKIPPED [1] tests\test_data_persistence_and_learner.py:309: PostgreSQL database unavailable in current environment
SKIPPED [1] tests\test_data_persistence_and_learner.py:340: PostgreSQL database unavailable in current environment
SKIPPED [1] tests\test_data_persistence_and_learner.py:375: PostgreSQL database unavailable in current environment
SKIPPED [1] tests\test_phase1_data.py:58..146 (10 tests): PostgreSQL database unavailable in current environment
SKIPPED [1] tests\test_phase1_data.py:134, 236 (2 tests): Redis service unavailable in current environment
SKIPPED [1] tests\test_phase2_safety.py:43, 72, 107 (3 tests): PostgreSQL database unavailable in current environment
SKIPPED [1] tests\test_phase2_safety.py:172: Redis unavailable in current environment
SKIPPED [1] tests\test_phase7_backtest.py:355: PostgreSQL database unavailable in current environment
SKIPPED [1] tests\test_phase8_learner.py:247: PostgreSQL database unavailable in current environment
```

---

### Item 3 — Replay Realism Audit & Rerun

**Fixes implemented in `scripts/run_phase4h_replay.py` (commit `f6cd019`):**
1. **No look-ahead:** `prepare_signal_bars()` slices `c.ts < cur_t` and passes `now=cur_t` to `resample_1m_to_timeframe(...)`.
2. **Next-bar open entry + slippage:** `compute_next_bar_entry()` fills at the first 1m bar open in `[cur_t, cur_t + 5m)` with `0.05%` slippage (`PaperBroker` default), re-anchoring SL/TP distances.
3. **Same-bar SL/TP ambiguity:** `check_bar_exit()` checks SL before TP (conservative).
4. **Squareoff:** Remaining open positions monitored through `15:05..15:15` bars and squared off at `15:20` IST price with `0.05%` exit slippage.
5. **Anti-look-ahead & realism tests (`tests/test_phase4h_replay_realism.py`):** `3 passed in 0.65s` (proving injecting `cur_t` / `cur_t+1m` bars fails under old slicing without `now=cur_t` and is ignored by `prepare_signal_bars`).

```text
==================== 10k (Default Limits) ====================
  2026-11-09: cycles=69 fee_pass=0/1782 props=0 fills=0 gross=+0.00 net=+0.00 maxDD=0.00%
  2026-11-11: cycles=69 fee_pass=0/3726 props=0 fills=0 gross=+0.00 net=+0.00 maxDD=0.00%
  2026-11-12: cycles=69 fee_pass=10/3726 props=10 fills=3 gross=-609.12 net=-734.76 maxDD=7.35%
  2026-11-18: cycles=69 fee_pass=0/3726 props=0 fills=0 gross=+0.00 net=+0.00 maxDD=0.00%
  2026-11-20: cycles=69 fee_pass=12/3726 props=12 fills=2 gross=+174.24 net=+94.33 maxDD=2.49%
  2026-11-23: cycles=69 fee_pass=0/3726 props=0 fills=0 gross=+0.00 net=+0.00 maxDD=0.00%

=== SUMMARY: 10k (Default Limits) (N=5 trades) ===
  Win Rate: 20.0% (1/5) | Expectancy: -0.652R (std=1.352R)
  95% CI on Expectancy: [-1.940R, +0.635R] -> WITHIN NOISE (0 in CI)
  Profit Factor: 0.35 | Gross: -434.88 | Fees: 205.55 | Net: -640.43
  Per-Strategy Breakdown:
    momentum           | N= 5 | WR= 20.0% | Exp=-0.652R | PF= 0.35 | Net=-640.43
  Max Intraday Drawdown across sessions: 7.35%

  --- Fill Ledger (first 5 trades) ---
    OLAELEC    | momentum         | BUY  | qty=437 | sig=11-12 10:00 | ent=10:00@36.95 | ext=10:05@36.47 (SL       ) | gross=-209.76 fees=43.67 net=-253.43 (-1.26R)
    OLAELEC    | momentum         | BUY  | qty=419 | sig=11-12 10:10 | ent=10:10@36.66 | ext=10:30@36.18 (SL       ) | gross=-201.12 fees=41.54 net=-242.66 (-1.26R)
    OLAELEC    | momentum         | BUY  | qty=413 | sig=11-12 10:35 | ent=10:35@36.20 | ext=11:35@35.72 (SL       ) | gross=-198.24 fees=40.43 net=-238.67 (-1.26R)
    IREDA      | momentum         | BUY  | qty=120 | sig=11-20 09:20 | ent=09:20@131.37 | ext=09:25@129.65 (SL       ) | gross=-206.40 fees=42.63 net=-249.03 (-1.25R)
    IREDA      | momentum         | BUY  | qty=104 | sig=11-20 09:30 | ent=09:30@129.63 | ext=14:55@133.29 (TP       ) | gross=+380.64 fees=37.28 net=+343.36 (+1.77R)

==================== 25k (Scaled Limits) ====================
  2026-11-09: cycles=69 fee_pass=1782/1782 props=802 fills=9 gross=+1596.48 net=+773.11 maxDD=5.18%
  2026-11-11: cycles=69 fee_pass=3726/3726 props=1983 fills=24 gross=+5167.58 net=+2821.64 maxDD=17.08%
  2026-11-12: cycles=69 fee_pass=2376/2376 props=1056 fills=9 gross=-1155.24 net=-1951.83 maxDD=10.02%
  2026-11-18: cycles=69 fee_pass=594/594 props=453 fills=9 gross=-2926.65 net=-3740.53 maxDD=14.96%
  2026-11-20: cycles=69 fee_pass=3726/3726 props=1699 fills=16 gross=+1225.91 net=-232.61 maxDD=12.40%
  2026-11-23: cycles=69 fee_pass=3618/3618 props=1696 fills=20 gross=+4425.59 net=+2616.04 maxDD=12.35%

=== SUMMARY: 25k (Scaled Limits) (N=87 trades) ===
  Win Rate: 46.0% (40/87) | Expectancy: +0.023R (std=1.473R)
  95% CI on Expectancy: [-0.287R, +0.333R] -> WITHIN NOISE (0 in CI)
  Profit Factor: 1.01 | Gross: +8333.67 | Fees: 8047.85 | Net: +285.82
  Per-Strategy Breakdown:
    momentum           | N=87 | WR= 46.0% | Exp=+0.023R | PF= 1.01 | Net=+285.82
  Max Intraday Drawdown across sessions: 17.08%

  --- Fill Ledger (first 5 trades) ---
    HCLTECH    | momentum         | SELL | qty= 89 | sig=11-09 12:35 | ent=12:35@1398.60 | ext=13:30@1404.90 (SL       ) | gross=-560.70 fees=92.65 net=-653.35 (-1.31R)
    BANKBARODA | momentum         | BUY  | qty=474 | sig=11-09 13:45 | ent=13:45@256.88 | ext=13:50@259.06 (TP       ) | gross=+1033.32 fees=91.80 net=+941.52 (+1.93R)
    BANKBARODA | momentum         | BUY  | qty=487 | sig=11-09 13:55 | ent=13:55@259.44 | ext=14:00@258.27 (SL       ) | gross=-569.79 fees=93.00 net=-662.79 (-1.31R)
    BANKBARODA | momentum         | BUY  | qty=475 | sig=11-09 14:05 | ent=14:05@259.32 | ext=14:15@258.15 (SL       ) | gross=-555.75 fees=91.85 net=-647.60 (-1.31R)
    IREDA      | momentum         | BUY  | qty=831 | sig=11-09 12:20 | ent=12:20@118.74 | ext=14:40@120.00 (TP       ) | gross=+1047.06 fees=83.40 net=+963.66 (+1.93R)
```

---

### Item 4 — Config Drift & Required Startup Env Guard (`f5ad528`)

```text
macros-macros-core-1 | env=paper armed=False phaseL=False multi=True kronos_cap=0.15 cap=10000.0 loss=1000.0 floor=8000.0 cut=15:00/15:20
macros-macros-exec-1 | env=paper armed=False phaseL=False multi=True kronos_cap=0.15 cap=10000.0 loss=1000.0 floor=8000.0 cut=15:00/15:20
macros-exec-watchdog-1 | env=paper armed=False phaseL=False multi=True kronos_cap=0.15 cap=10000.0 loss=1000.0 floor=8000.0 cut=15:00/15:20
macros-risk-guard-1 | env=paper armed=False phaseL=False multi=True kronos_cap=0.15 cap=10000.0 loss=1000.0 floor=8000.0 cut=15:00/15:20
macros-macros-learner-1 | env=paper armed=False phaseL=False multi=True kronos_cap=0.15 cap=10000.0 loss=1000.0 floor=8000.0 cut=15:00/15:20
macros-dashboard-1 | env=paper armed=False phaseL=False multi=True kronos_cap=0.15 cap=10000.0 loss=1000.0 floor=8000.0 cut=15:00/15:20
macros-upstox-token-refresh-1 | env=paper armed=False phaseL=False multi=True kronos_cap=0.15 cap=10000.0 loss=1000.0 floor=8000.0 cut=15:00/15:20
macros-upstox-ip-cron-1 | env=paper armed=False phaseL=False multi=True kronos_cap=0.15 cap=10000.0 loss=1000.0 floor=8000.0 cut=15:00/15:20
6 passed, 1 warning in 11.20s
```

---

### Item 5 — Watchdog Real `stop redis` Drill & Heartbeat Log Volume (`db7836c`)

```text
Heartbeat written lines since container start: 21 (rate = 2/min = 120/hr)
{"ts": "2026-11-26 07:56:07,315", "lvl": "INFO", "svc": "exec", "msg": "Heartbeat written: macros:heartbeat:exec"}

Drill start: 2026-11-26T02:36:21Z (docker stop macros-redis-1; sleep 95; docker start macros-redis-1; sleep 35)
2026-11-26T02:35:53.196025781Z [HEALTHY] Heartbeat OK (age: 15.2s)
2026-11-26T02:36:27.173949681Z watchdog cannot read Redis: Error -2 connecting to redis:6379. Name or service not known.
2026-11-26T02:36:28.009032775Z [CRITICAL] watchdog cannot read Redis: Error -2 connecting to redis:6379. Name or service not known.
2026-11-26T02:37:01.973113981Z watchdog cannot read Redis: Error -2 connecting to redis:6379. Name or service not known.
2026-11-26T02:37:01.973154180Z [CRITICAL] watchdog cannot read Redis: Error -2 connecting to redis:6379. Name or service not known.
2026-11-26T02:38:03.766141015Z [HEALTHY] Heartbeat OK (age: 115.8s)
2026-11-26T02:38:33.770400699Z [HEALTHY] Heartbeat OK (age: 13.8s)
```
`exec/position_manager.py:395` lowered from `log.info(...)` to `log.debug(...)`.

---

### Item 6 — Secrets `git-filter-repo` on Local Clone (`C:\tmp\macros_clone_for_filter`, no force-push)

```text
=== BEFORE git grep ===
f5ad5286f5866993dcfe6ead7c30cc42d772282d:macros/docs/reports/macros_phase4f_report.md:2
f5ad5286f5866993dcfe6ead7c30cc42d772282d:macros/docs/reports/macros_phase4g_report.md:5
... (15 commit:file hits across 12 commits including d2ee411 and 547dc05)
=== AFTER git grep ===
0 hits across all commits
```

---

### Item 7 — Mutation Testing (`a08e51b`)

- **Equivalent mutant:** `M6` (`exec/position_manager.py:404`, `is_equity_market_open` is computed and unused in `scan_open_positions()`).
- **Non-equivalent survived mutants (27):** `G2, G3, G7, G8`, `K2, K4, K6, K7, K8`, `M2, M3, M5, M7, M8, M9`, `P1, P3, P5, P7, P8, P9`, `C1, C3, C4, C5, C8, C9` — representing either targeted-subset test omissions or host-skipped DB/Redis assertions.

```text
=== MUTATION SUMMARY: 17/45 KILLED (37.8%), 28 SURVIVED ===
  risk_guard/guard.py       : 5/9 killed (55.6%)
  risk_guard/killswitch.py  : 4/9 killed (44.4%)
  exec/position_manager.py  : 2/9 killed (22.2%)
  exec/paper_broker.py      : 3/9 killed (33.3%)
  risk_guard/caps.py        : 3/9 killed (33.3%)
```

---

### Item 8 — Equity Decision Table (10k vs 25k, Report Only)

| Metric | ₹10,000 (Default) | ₹25,000 (Scaled) | Notes |
| :--- | :--- | :--- | :--- |
| **`START_CAPITAL_INR`** | ₹10,000 | ₹25,000 | 2.5× capital |
| **`DAILY_LOSS_LIMIT_INR` (10%)** | ₹1,000 | ₹2,500 | Scaled proportionally |
| **`EQUITY_FLOOR_INR` (80%)** | ₹8,000 | ₹20,000 | Scaled proportionally |
| **`1R` Risk / Trade (2%)** | ₹200 | ₹500 | `MAX_RISK_PER_TRADE_PCT=2.0` |
| **Max Fee Cap (`MAX_COST_R=0.25`)** | ₹50.00 | ₹125.00 | Round-trip NSE MIS equity |
| **Fee-Gate Pass Rate (6 sessions)** | `22 / 20,412` (`0.11%`) | `15,822 / 15,822` (`100.0%`) | 10k starves on `fee_R > 0.25` |
| **Expected Trades / Day** | `0.83` (`5` trades / 6 days) | `14.50` (`87` trades / 6 days) | Realistic next-bar replay |
| **Avg Fee Drag / Trade in R** | `0.206R` (`₹41.11` / ₹200) | `0.185R` (`₹92.50` / ₹500) | On executed trades; `96.6%` of 25k gross eaten by fees |
| **Replay Expectancy (95% CI)** | `-0.652R` `[-1.940R, +0.635R]` | `+0.023R` `[-0.287R, +0.333R]` | **Both within noise (0 in CI)** |
