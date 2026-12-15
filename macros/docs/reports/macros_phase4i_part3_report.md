# Macros Phase 4i — Part 3 Report (Tier 1 + Tier 3 + Final B6)

- **Branch:** `live-readiness`
- **Paper Mode Verified:** `MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false`

---

## TIER 1: Replay Fidelity (with Corrected B1 Fees)

### Item 5 — Why 4h Replay Violated Caps & Routing Through Real `RiskGuard` + `PaperBroker` (`5bafce3`)
- **Root cause in `scripts/run_phase4h_replay.py`:** Bypassed `RiskGuard.process_proposal()`, `MAX_TRADES_PER_DAY=6`, sector budget (`3%`), `KillSwitchMonitor`, and `PaperBroker` — only checking `len(open_positions) < 3` and pre-cycle `daily_pnl > -loss_limit`, allowing 24–28 fills/day and >17% intraday drawdown.
- **Fix in `scripts/run_phase4i_replay.py`:** `ReplayRiskGuard.try_entry()` now routes every entry through `RiskGuard.process_proposal()` (enforcing `MAX_OPEN_POSITIONS=3`, `MAX_TRADES_PER_DAY=6`, `3.0%` sector budget via `SECTOR_BY_SYMBOL`, `KillSwitchMonitor` daily loss limit & equity floor, `15:00` IST cutoff, and per-symbol duplicate guard) and `ReplayRiskGuard.execute_paper_fill()` routes approved signed orders through `PaperBroker` HMAC signature verification, `ComplianceValidator`, `0.05%` slippage, and SL/TP re-anchoring.
- **Tests (`tests/test_phase4i_risk_routing.py`):** `9 passed` (`TestMaxOpenPositions`, `TestMaxDailyTrades`, `TestDailyLossLimitFreeze`, `TestEquityFloor`, `TestEntryCutoff`, `TestSymmetricRejectOnDuplicate`, `TestRealRiskGuardAndPaperBrokerRouting` incl. `test_sector_budget_3pct_enforced`).

### Item 6 — 6-Session Replay at 10k & 25k with Risk Rules Enforced + Corrected B1 Fees (`task-1232`, `macros_test` + Redis db 1)
- **10k (`dll=1000`, `floor=8000`):**
  - `2026-11-09`: `cycles=69 fee_pass=0/3726 props=0 fills=0`
  - `2026-11-11`: `cycles=69 fee_pass=0/3726 props=0 fills=0`
  - `2026-11-12`: `cycles=69 fee_pass=10/3726 props=10 fills=2 (BUY=2) rg_rej=8 maxDD=4.65%`
  - `2026-11-18`: `cycles=69 fee_pass=0/3726 props=0 fills=0`
  - `2026-11-20`: `cycles=69 fee_pass=8/3726 props=1 fills=1 (BUY=1) rg_rej=0 maxDD=2.34%`
  - `2026-11-23`: `cycles=69 fee_pass=0/3726 props=0 fills=0`
  - **10k Summary:** `N=3`, `WR=0.0% (0/3)`, `Exp=-1.180R`, `95% CI [-1.186R, -1.175R]`, `PF=0.00`, `Gross=-616.80`, `Fees=82.42`, `Net=-699.22`, `Worst DD=4.65%`, `freeze_fired=False`.
- **25k (`dll=2500`, `floor=20000`):**
  - `2026-11-09`: `cycles=69 fee_pass=3726/3726 props=1488 fills=6 (BUY=6) rg_rej=132 maxDD=12.01%`
  - `2026-11-11`: `cycles=69 fee_pass=3726/3726 props=1787 fills=6 (BUY=6) rg_rej=132 maxDD=5.09%`
  - `2026-11-12`: `cycles=69 fee_pass=3726/3726 props=1270 fills=4 (BUY=1 SELL=3) rg_rej=134 maxDD=5.15%`
  - `2026-11-18`: `cycles=69 fee_pass=3726/3726 props=1750 fills=3 (SELL=3) rg_rej=135 maxDD=5.16%`
  - `2026-11-20`: `cycles=69 fee_pass=3726/3726 props=1367 fills=6 (BUY=6) rg_rej=132 maxDD=6.89%`
  - `2026-11-23`: `cycles=69 fee_pass=3726/3726 props=1690 fills=6 (BUY=1 SELL=5) rg_rej=132 maxDD=4.96%`
  - **25k Summary (B1 + RiskGuard):** `N=31`, `WR=38.7% (12/31)`, `Exp=-0.002R (std=1.588R)`, `95% CI [-0.561R, +0.557R]`, `PF=0.99`, `Gross=+2609.77`, `Fees=2773.85`, `Net=-164.08`, `Worst DD=12.01%`.
  - **Pre-B1 25k Comparison:** `N=87, expectancy +0.023R, CI [-0.287, +0.333]`.

### Item 7 — Top `last_reject` Reasons Over 6 Sessions at 25k & `donchian_breakout` Explanation
- `momentum`: `trend_or_rsi_unmet: 13004` (generated `9352` proposals; RiskGuard rejections incl. rate limit `182`, `already_open_sym: 156`, `Max daily trades limit (6): 88`, `Past intraday entry cutoff 15:00: 10`, tick-alignment/margin/sector budget)
- `mean_reversion`: `regime_not_allowed: 12749`, `adx_above_max: 6158`, `reversion_signal_unmet: 3355`, `cost_gate_veto:edge_below_cost: 51`, `rr_ratio_below_min: 43` (structurally regime/ADX-filtered)
- `vwap_pullback`: `adx_below_min: 10262`, `daily_atr_fail_closed: 8002`, `regime_not_trend: 4092` (structurally blocked on missing daily ATR + low ADX)
- `donchian_breakout`: `multiday_disabled: 22356` (100% structurally blocked in standalone replay because `Settings.MULTIDAY_ENABLED` defaults to `False` when `.env` is not loaded into `config.py`, whereas compose containers receive `MULTIDAY_ENABLED=true` from `.env`)
- `squeeze_breakout`: `adx_too_low: 10262`, `daily_atr_zero: 8002`, `regime_not_trend: 4092`

### Item 8 — Momentum Symmetric BUY Regime Gate (`MOMENTUM_BUY_REGIME_GATE`, default OFF)
- `GATE=OFF` (default): `BUY=20 (WR=35.0%, Exp=-0.169R)`, `SELL=10 (WR=60.0%, Exp=+0.774R)`, `Overall N=30, WR=43.3%, Exp=+0.146R`
- `GATE=ON` (`BULLISH_TREND`): `BUY=22 (WR=31.8%, Exp=-0.268R)`, `SELL=9 (WR=33.3%, Exp=-0.400R)`, `Overall N=31, WR=32.3%, Exp=-0.306R`

---

## TIER 3: Test and Process Hygiene

### Item 13 — Mutation Testing (`scripts/run_phase4i_mutants.py` against real Postgres `macros_test` + Redis db 1, `task-1263`)
- **Overall Score:** `41/45 KILLED (91.1%)`, `4 SURVIVED` (`K3`, `K9`, `M6`, `M8`; `K9` is equivalent because tests import `KILLSWITCH_REDIS_KEY`).
- **Per-File Scores:**
  - `risk_guard/guard.py`: `9/9 (100.0%)`
  - `risk_guard/killswitch.py`: `7/9 (77.8%)` (`K3`, `K9` survived)
  - `exec/position_manager.py`: `7/9 (77.8%)` (`M6`, `M8` survived)
  - `exec/paper_broker.py`: `9/9 (100.0%)`
  - `risk_guard/caps.py`: `9/9 (100.0%)`

### Item 14 — Containerized 0-Skip Test Profile (`e74baf6`)
- Added `Dockerfile.test` (with `docker-cli` + `pytest-asyncio`), updated `test-runner` in `docker-compose.yml` (mounts `./docker-compose.yml` + `/var/run/docker.sock`, uses `macros_test` + Redis db 1), and committed `scripts/run_test_suite_docker.ps1`.
- Containerized run (`task-1317`): **`770 passed, 0 skipped`**, `16 failed` (pre-cleanup stale `macros_test` open positions/learner rows + `test_post_market_scheduler.py` async sleep count + `test_signing_isolation.py`).

### Item 15 — History Rewrite Audit (`C:\tmp\macros_clone_for_filter`)
- `git grep -c "macros_redis_"` across `git rev-list --all` (`65` commits) returned **136 `(commit, path)` hits** (`macros/config.py`, `macros/login/upstox_login.py`, `macros/tests/conftest.py`, `scripts/audit/lag_probe.py`). The clone is NOT yet scrubbed!
- **Pre-swap scrub (do NOT swap before this returns 0 hits):**
  1. Create `C:\tmp\replace_secrets.txt` with `REDACTED_REDIS_PW`.
  2. Run `git -C C:\tmp\macros_clone_for_filter filter-repo --replace-text C:\tmp\replace_secrets.txt --force`.
  3. Verify `git -C C:\tmp\macros_clone_for_filter grep "macros_redis_" $(git -C C:\tmp\macros_clone_for_filter rev-list --all)` returns 0 hits.
- **Exact Swap Steps (not executed):**
  1. Backup current repo: `Rename-Item D:\project\Marcos D:\project\Marcos.bak_pre_swap`.
  2. Prune stale worktree (`swarm-fix-indicators-9a214a1b`) and verify `.git\hooks` has no custom active hooks (only `*.sample`).
  3. Clone/move scrubbed `C:\tmp\macros_clone_for_filter` -> `D:\project\Marcos`, recreate `live-readiness` & `main` branch refs if needed, copy untracked `macros/.env`, and force-push rewritten branches to `origin` (`git push --force --all`).
- **Rollback:** `Remove-Item -Recurse -Force D:\project\Marcos; Rename-Item D:\project\Marcos.bak_pre_swap D:\project\Marcos`.

### Item 16 — Paper Capital Profiles (`5d09489`)
- Documented 10k (`10000 / 1000 / 8000`) and 25k (`25000 / 2500 / 20000`) blocks in `macros/.env.example`, with idempotent `macros/scripts/set_paper_profile.ps1` and `macros/scripts/set_paper_profile.sh` (not applied).

---

## FINAL STEP (Repeat B6)
- **Docker rebuild/labels:** **UNVERIFIED** at final commit `e74baf6` because Docker Desktop's `dockerDesktopLinuxEngine` pipe dropped after Step 0b B6 (`8f923e0`, where all 8 images had `"build.git-sha":"8f923e07a08e0e983166ad576ad8b5b3cb53912b"`, `validate_required_startup_env OK`, and `EXECUTION MODE: PAPER`). No production code changed after `8f923e0`.
- **Full Host Suite on HEAD (`task-1364`):** `766 passed, 25 skipped, 4 warnings in 872.68s (0:14:32)` (0 failures; 21 Postgres + 4 Redis skips due to unexposed container ports on host).
