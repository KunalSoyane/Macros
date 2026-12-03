# Phase 4i — Step 0c Report (C1–C11)

**Branch:** `live-readiness`  
**HEAD (at C11 build):** `a473a4e8157529291daae8796a5b952bea02d0af`  
**Mode:** `PAPER` (`MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false`)  
**DB / Redis Isolation:** Replay & tests run strictly against `macros_test` and Redis `db=1` (`audit_guard.py` active).

---

## C1 — Replay Parity & Daily Candles
- **Effective-settings diff** (bare `docker run --rm macros-macros-core` vs running `macros-macros-core-1`):
  `{"MULTIDAY_ENABLED": [false, true], "STRATEGY_ORB_ENABLED": [true, false], "KRONOS_ENABLED": [true, false]}`
- **Fixes in `macros/scripts/run_phase4i_replay.py` (commit `924ee9b`):**
  - Added `sync_core_settings()` to match `macros-macros-core-1` runtime flags (`MULTIDAY_ENABLED=True`, `STRATEGY_ORB_ENABLED=False`, `KRONOS_ENABLED=False`).
  - Added `build_daily_ohlc()` aggregating prior-day 1m candles (`< target_date` IST) so `daily_atr` is not fail-closed.
- **Outcome (25k profile, 6 sessions):** `vwap_pullback` and `donchian_breakout` now propose alongside `momentum`:
  - `momentum`: `8,028` proposals (`36` fills)
  - `vwap_pullback`: `5,292` proposals
  - `donchian_breakout`: `301` proposals

---

## C2 — Item 8 Nondeterminism Fix & Momentum BUY Regime Gate
- **Root cause:** Wall-clock `time.time()` order-rate throttling in `macros/risk_guard/compliance.py:41` (`Order rate limit (2/s) exceeded. Throttling.`) caused nondeterministic rejections depending on CPU speed, explaining why Item 8 Gate OFF (`N=30, +0.146R`) differed from Item 6 baseline (`N=31, -0.002R`) and why Gate ON previously raised BUY fills from `20` to `22`.
- **Fix:** Set `max_orders_per_sec = 1000` in `ReplayRiskGuard.__init__`.
- **Determinism check:** `IDENTICAL=True (N_base=36, N_gate_off=36)`.
- **Results (25k, 6 sessions):**
  - **GATE=OFF:** `BUY=24 WR=45.8% Exp=+0.183R 95%CI=[-0.534R, +0.900R]`; `SELL=12 WR=50.0% Exp=+0.316R 95%CI=[-0.726R, +1.358R]`; `Overall N=36 WR=47.2% Exp=+0.227R 95%CI=[-0.309R, +0.763R]`
  - **GATE=ON:** `BUY=24 WR=45.8% Exp=+0.183R 95%CI=[-0.534R, +0.900R]`; `SELL=12 WR=50.0% Exp=+0.316R 95%CI=[-0.726R, +1.358R]`; `Overall N=36 WR=47.2% Exp=+0.227R 95%CI=[-0.309R, +0.763R]`
  - Both ledgers are identical (36 trades; Gate OFF and Gate ON match 1:1 after removing wall-clock throttling).

---

## C3 — 2026-11-09 25k Freeze Investigation & Session Telemetry
- **Trade ledger (`2026-11-09`, 25k, 6 fills):**
  1. `SUNPHARMA | momentum | BUY  | qty=65  | ent=09:20@1919.96 | ext=10:25@1936.26 (TP) | gross=+1059.50 fees=91.78 net=+967.72 (+1.938R)`
  2. `SUNPHARMA | momentum | BUY  | qty=66  | ent=10:30@1939.97 | ext=10:40@1931.24 (SL) | gross=-576.18  fees=92.46 net=-668.64 (-1.306R)`
  3. `INFY      | momentum | SELL | qty=110 | ent=10:45@1147.53 | ext=11:35@1152.70 (SL) | gross=-568.70  fees=92.15 net=-660.85 (-1.309R)`
  4. `IREDA     | momentum | BUY  | qty=758 | ent=11:40@118.46  | ext=11:40@117.75  (SL) | gross=-538.18  fees=78.90 net=-617.08 (-1.252R)`
  5. `IREDA     | momentum | BUY  | qty=758 | ent=11:50@117.87  | ext=12:45@119.20  (TP) | gross=+1008.14 fees=79.19 net=+928.95 (+1.945R)`
  6. `IREDA     | momentum | BUY  | qty=991 | ent=12:50@119.21  | ext=13:25@118.65  (SL) | gross=-554.96  fees=88.96 net=-643.92 (-1.300R)`
- **Realized-PnL timeline:** `[('10:25', 967.72, 25967.72), ('10:40', 299.08, 25299.08), ('11:35', -361.77, 24638.23), ('11:40', -978.85, 24021.15), ('12:45', -49.9, 24950.1), ('13:25', -693.82, 24306.18)]`
- **Kill switch:** `freeze_fired=False(None)` — `daily_pnl` bottomed at `-978.85` (above `-2,500` daily loss limit).
- **Drawdown:** `maxDD_real=7.50%`, `maxDD_mtm=7.74%`. (The prior `12.01%` figure occurred under unfixed nondeterministic rate-limiting from an earlier intraday peak without `daily_pnl` breaching `-2,500`.)
- Added `maxDD_real`, `maxDD_mtm`, and `freeze_fired` to every session row.

---

## C4 — Cost Gate Verification
- **Call chain:** `core/analysis/screener.py:245` `check_fee_viability` -> `size_position()` -> `exec/fees.py:calculate_round_trip_fees()`.
- **10k samples (09:20):**
  - `ADANIPORTS`: `price=1936.8, qty=25, notional=48420.0, fees=64.38, fee_R=0.3324, viable=False`
  - `AXISBANK`: `price=1312.6, qty=38, notional=49878.8, fees=64.90, fee_R=0.3253, viable=False`
  - `BAJFINANCE`: `price=1074.55, qty=46, notional=49429.3, fees=64.74, fee_R=0.3274, viable=False`
  - `BANKBARODA`: `price=249.07, qty=200, notional=49814.0, fees=64.87, fee_R=0.3256, viable=False`
  - `BEL`: `price=395.9, qty=126, notional=49883.4, fees=64.90, fee_R=0.3253, viable=False`
  - Because notional `~₹48.4k–49.9k > ₹33,333.33`, the flat `₹20/leg` brokerage cap already bound before and after B1, leaving `18` passes unchanged at 10k.
- **25k samples (09:20):** `fee_R=0.1833..0.1839`, `notional ~₹124k`, `viable=True` (`100%` pass, `3726/3726` per session).
- **Denominator:** `22,356 = 6 sessions * 69 cycles * 54 symbols` (vs `14,472` in the earlier broken replay that exited early).

---

## C5 — Item 6 Redo (Per-Session, Per-Strategy, Exits, Gross/Fees/Net)
- **10k profile:**
  - `2026-11-12`: `fee_pass=10/3726, fills=2, exits={'SL': 2}, gross=-410.40, fees=54.75, net=-465.15, meanR=-1.183R, maxDD_mtm=4.65%, freeze_fired=False(None)`
  - `2026-11-20`: `fee_pass=8/3726, fills=1, exits={'SL': 1}, gross=-206.40, fees=27.67, net=-234.07, meanR=-1.175R, maxDD_mtm=2.34%, freeze_fired=False(None)`
  - Other 4 sessions (`11-09, 11-11, 11-18, 11-23`): `0` fills.
  - **Total 10k:** `N=3, WR=0.0% (0/3), Exp=-1.180R, 95%CI=[-1.186R, -1.175R], PF=0.00, Gross=-616.80, Fees=82.42, Net=-699.22, worst_MTM_DD=4.65%` (`momentum` 3 trades).
- **25k profile:**
  - `2026-11-09`: `fills=6, exits={'TP':2,'SL':4}, gross=-170.38, fees=523.44, net=-693.82, meanR=-0.214R, maxDD_real=7.50%, maxDD_mtm=7.74%, freeze_fired=False(None)`
  - `2026-11-11`: `fills=6, exits={'TP':3,'SL':3}, gross=+1451.68, fees=554.33, net=+897.35, meanR=+0.317R, maxDD_real=5.08%, maxDD_mtm=5.08%, freeze_fired=False(None)`
  - `2026-11-12`: `fills=6, exits={'SL':4,'TP':2}, gross=-211.63, fees=536.04, net=-747.67, meanR=-0.231R, maxDD_real=7.63%, maxDD_mtm=7.99%, freeze_fired=False(None)`
  - `2026-11-18`: `fills=6, exits={'SL':4,'TP':2}, gross=-185.57, fees=544.97, net=-730.54, meanR=-0.225R, maxDD_real=5.15%, maxDD_mtm=6.67%, freeze_fired=False(None)`
  - `2026-11-20`: `fills=6, exits={'TP':4,'SL':2}, gross=+3161.64, fees=557.57, net=+2604.07, meanR=+0.860R, maxDD_real=2.58%, maxDD_mtm=3.27%, freeze_fired=False(None)`
  - `2026-11-23`: `fills=6, exits={'SL':2,'TP':4}, gross=+3168.69, fees=514.60, net=+2654.09, meanR=+0.857R, maxDD_real=4.91%, maxDD_mtm=6.02%, freeze_fired=False(None)`
  - **Total 25k:** `N=36, WR=47.2% (17/36), Exp=+0.227R (std=1.641R), 95%CI=[-0.309R, +0.763R], PF=1.32, Gross=+7214.43, Fees=3230.95, Net=+3983.48, worst_MTM_DD=7.99%` (`momentum` 36 trades, `Exits={'TP': 17, 'SL': 19}`).

---

## C6 — Mutants (`5483944`)
- Diffed `run_phase4h_mutants.py` vs `run_phase4i_mutants.py` (added `tests/test_phase4i_mutant_killers.py`).
- Added killer tests for `K3`, `M6`, `M8` (`test_k3_equity_floor_exact_boundary_triggers_freeze`, `test_m6_market_open_915`, `test_m8_shutdown_flag_halts_scan`).
- **Score:** `44/45 KILLED (97.8%)`; `1 SURVIVED` (`K9`, equivalent mutant mutating `KILLSWITCH_REDIS_KEY`).
- **Excluding equivalent `K9`:** **`44/44 (100.0%)`**.
- **Per-file:** `guard.py 9/9 (100%)`, `killswitch.py 8/9 (88.9%)`, `position_manager.py 9/9 (100%)`, `paper_broker.py 9/9 (100%)`, `caps.py 9/9 (100%)`.

---

## C7 — Hermetic Test Suite (`a473a4e`)
- Added per-test `clean_test_db_and_redis` in `macros/tests/conftest.py` (truncating `macros_test` state tables except `candles`, `instruments`, `alembic_version`, `audit_log`, `strategy_parameters`; flushing Redis `db=1`).
- Added `audit_log` immutability trigger on `macros_test`, mounted `../brain:/brain:ro` and `../docs:/docs:ro` in `test-runner`, fixed `test_phase1_data.py:238`, `test_data_persistence_and_learner.py:249`, `test_post_market_scheduler.py:61`, `test_phase8_learner.py:267`.
- **Containerized full suite:** **`788 passed, 0 failed, 0 skipped, 2 warnings in 646.65s`**.

---

## C8 — Git History Secret Rewrite Verification
- Inspected `C:\tmp\macros_clone_for_filter` for the legacy password:
  - `distinct_commits: 34`, `distinct_paths: ['macros/config.py', 'macros/login/upstox_login.py', 'macros/tests/conftest.py', 'scripts/audit/lag_probe.py']`, `total_hits: 136`, **`HEAD_hits: []`**.
- Ran `git filter-repo --replace-text` in `C:\tmp\macros_clone_for_filter`:
  - **`post_rewrite_hits: 0`**, **`remotes: ''`** (`filter-repo` strips `origin`). Did NOT swap live repo.

---

## C9 — MIS Leverage Table & External List
- **54-symbol `/v2/charges/margin` (`product="I"`):** `5.0000x` confirmed across all 54 symbols.
- **External Upstox published MIS leverage list:** `https://assets.upstox.com/market-quote/instruments/exchange/MIS.json.gz` returned `403`, and `NSE.json.gz` has `has_lev: False` -> **UNVERIFIED**.

---

## C10 — Trade Timestamp IST Parser (`087624c`)
- Added `parse_upstox_trade_timestamp()` in `macros/core/data/upstox_client.py` and `test_c10_parse_trades_for_day_dd_mon_yyyy_timestamp_assumes_ist` in `macros/tests/test_upstox_client_contract.py` (`11 passed`).

---

## C11 — Container Rebuild & Parity Verification
- All 8 `--profile core` images rebuilt with `GIT_SHA=a473a4e8157529291daae8796a5b952bea02d0af` and force-recreated.
- Startup logs across all 8 containers confirm `validate_required_startup_env OK` and `EXECUTION MODE: PAPER` (on `core` and `exec`).
