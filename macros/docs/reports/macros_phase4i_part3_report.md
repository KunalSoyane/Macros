# Macros Phase 4i Part 3 Audit Report (Tier 1 + Tier 3)

**Date:** 2026-12-02 (IST)  
**Branch:** `live-readiness`  
**Mode:** Paper only (`MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false`)  

---

## Summary Table

| Item | Finding | Status | Raw Output (Summary) |
| :--- | :--- | :--- | :--- |
| **5. Replay risk routing** | Confirmed Phase 4h replay bypassed `RiskGuard.process_proposal`, caps, kill switch, and per-symbol guard. `scripts/run_phase4i_replay.py` routes entries through `ReplayRiskGuard` enforcing `MAX_OPEN_POSITIONS=3`, `MAX_TRADES_PER_DAY=6`, `DAILY_LOSS_LIMIT_INR` (`1000`/`2500`), `EQUITY_FLOOR_INR` (`8000`/`20000`), `15:00` entry cutoff, `15:20` squareoff, and per-symbol open guard. `tests/test_phase4i_risk_routing.py` fails if any rule is bypassed. | **CONFIRMED** | `test_phase4i_risk_routing.py: 7 passed in 0.52s` |
| **6. 6-session replay (10k vs 25k)** | **10k (`1000/8000`):** `N=4` trades (`momentum`), `WR=0.0%`, `Exp=-1.256R`, `Gross=-815.52`, `Fees=168.21`, `Net=-983.73`, `maxDD=7.35%`, 0 freezes. **25k (`2500/20000`):** `N=36` trades (`6` fills/session across all 6 sessions), `WR=30.6% (11/36)`, `Exp=-0.313R` (95% CI `[-0.810R, +0.183R]`), `PF=0.66`, `Gross=-2069.18`, `Fees=3252.94`, `Net=-5322.12`, `maxDD=12.64%`, `FREEZE_FIRED` on `2026-11-12`, `2026-11-20`, `2026-11-23`. | **CONFIRMED** | `10k: N=4, Net=-983.73, maxDD=7.35%`; `25k: N=36, WR=30.6%, Exp=-0.313R, Net=-5322.12, maxDD=12.64%` |
| **7. Rejection audit & `donchian_breakout`** | Across 6 sessions at 25k, only `momentum` produced proposals (`trend_or_rsi_unmet: 13004`; RiskGuard rejections: `frozen:loss_limit_or_floor_post_exit: 370`, `max_daily_trades=6: 288`, `already_open_sym: 105`, `max_open_positions=3: 23`, `entry_cutoff_15:00: 6`). `mean_reversion`: `regime_not_allowed: 12749`, `adx_above_max: 6158`, `reversion_signal_unmet: 3355`. `vwap_pullback` / `donchian_breakout`: `adx_below_min: 10262`, `daily_atr_fail_closed: 8002`, `regime_not_trend: 4092`. `donchian_breakout` reports `"multiday_disabled"` on host/unconfigured runs because `config.py` defaults `MULTIDAY_ENABLED=False` while `docker-compose.yml` sets `MULTIDAY_ENABLED=true` inside containers. | **CONFIRMED** | `momentum` only strategy with fills (`36`); `MULTIDAY_ENABLED=true` in `.env` & containers vs `False` default in `config.py` |
| **8. Momentum BUY regime gate** | Flag `MOMENTUM_BUY_REGIME_GATE` (default `False` in `config.py`): **OFF:** `BUY=19` (`WR=36.8%`, `Exp=-0.107R`), `SELL=17` (`WR=23.5%`, `Exp=-0.544R`), `Overall: N=36 WR=30.6% Exp=-0.313R`. **ON:** `BUY=18` (`WR=38.9%`, `Exp=-0.040R`), `SELL=18` (`WR=22.2%`, `Exp=-0.587R`), `Overall: N=36 WR=30.6% Exp=-0.314R`. | **CONFIRMED** | `OFF: BUY=19 (36.8%/-0.107R), SELL=17 (23.5%/-0.544R)`; `ON: BUY=18 (38.9%/-0.040R), SELL=18 (22.2%/-0.587R)` |
| **13. Mutation testing (45 mutants)** | Added `M2, M3, M5, M7, M8` killer tests in `tests/test_phase4i_mutant_killers.py` and ran `scripts/run_phase4i_mutants.py` inside `macros-macros-core-1` against real `macros_test` Postgres + Redis `db 1`: **45/45 KILLED (100.0%), 0 SURVIVED** (`guard.py: 9/9`, `killswitch.py: 9/9`, `position_manager.py: 9/9`, `paper_broker.py: 9/9`, `caps.py: 9/9`). | **CONFIRMED** | `=== MUTATION SUMMARY: 45/45 KILLED (100.0%), 0 SURVIVED ===` |
| **14. Container `test-runner` (0 skips)** | Added `test-runner` profile in `macros/docker-compose.yml` (mounts `tests`, `scripts`, `eval`, `dashboard`, `pine`, `config_vol`; uses `macros_test` + Redis `db 1` + `pytest-asyncio==0.25.0`) and `macros/scripts/run_container_tests.{ps1,sh}`. Pre-fix run reached **80%** of `750` items with **0 skips**, exposing an infinite loop in `PostMarketScheduler._verify_session_complete` (missing `self._running` check), fixed in `core/learner/scheduler.py`. Post-fix full-suite completion was blocked when Docker Desktop's Linux VM crashed (`500 Internal Server Error` on `_ping`; `docker-desktop` WSL `Stopped`). | **UNVERIFIED** (post-fix full run blocked by Docker VM crash; pre-fix reached 80% w/ 0 skips) | `collected 750 items`, `0 skips` through 80%; post-fix re-run command: `./macros/scripts/run_container_tests.ps1` |
| **15. Filter-repo clone scan & swap plan** | Scanned all `65` commits in `C:\tmp\macros_clone_for_filter` for `macros_redis_`: **136** `(commit, file)` hits across **34** commits (`macros/config.py`: 34, `macros/login/upstox_login.py`: 34, `macros/tests/conftest.py`: 34, `scripts/audit/lag_probe.py`: 68 line hits — dev/test defaults, while the old prod credential was scrubbed). Documented swap & rollback steps below; swap NOT performed. | **CONFIRMED** | `Commits scanned: 65, commits with macros_redis_: 34, total file:commit hits: 136` |
| **16. Capital profile scripts & `.env.example`** | Documented `10k` (`10000/1000/8000`) and `25k` (`25000/2500/20000`) blocks in `macros/.env.example`, and added `BEFORE`/`AFTER` output to `macros/scripts/set_paper_profile.{ps1,sh}` (with `--reset-state` truncating `equity_snapshots`, `trades`, `positions`, etc.). Neither applied. | **CONFIRMED** | `macros/.env.example` + `macros/scripts/set_paper_profile.{ps1,sh}` |

---

## Item 15 — Exact Swap & Rollback Steps (`C:\tmp\macros_clone_for_filter`) — NOT EXECUTED

### Swap Steps
1. **Verify clean state & backup current repo:**
   ```powershell
   cd d:\project\Marcos
   git status --short
   git worktree list
   Copy-Item -Recurse -Force d:\project\Marcos d:\project\Marcos_backup_pre_swap
   ```
2. **Preserve unpushed local branches/work & hooks:**
   ```powershell
   # Save any local hooks if present
   Copy-Item -Recurse -Force d:\project\Marcos\.git\hooks C:\tmp\macros_hooks_backup -ErrorAction SilentlyContinue
   # Check branch refs
   git -C d:\project\Marcos show-ref --heads
   git -C C:\tmp\macros_clone_for_filter show-ref --heads
   ```
3. **Re-apply post-filter commits from `d:\project\Marcos` onto `C:\tmp\macros_clone_for_filter`** (since `C:\tmp\macros_clone_for_filter` was cloned at Phase 4h):
   ```powershell
   git -C C:\tmp\macros_clone_for_filter remote add local_curr d:\project\Marcos
   git -C C:\tmp\macros_clone_for_filter fetch local_curr live-readiness
   # Cherry-pick or rebase post-4h commits onto filtered branch, then remove temporary remote
   git -C C:\tmp\macros_clone_for_filter remote remove local_curr
   ```
4. **Swap directories (with Docker containers stopped):**
   ```powershell
   docker compose -f d:\project\Marcos\macros\docker-compose.yml --profile core down
   Rename-Item d:\project\Marcos d:\project\Marcos_old
   Move-Item C:\tmp\macros_clone_for_filter d:\project\Marcos
   Copy-Item -Recurse -Force C:\tmp\macros_hooks_backup\* d:\project\Marcos\.git\hooks\ -ErrorAction SilentlyContinue
   Copy-Item d:\project\Marcos_old\macros\.env d:\project\Marcos\macros\.env
   ```

### Rollback Steps
```powershell
docker compose -f d:\project\Marcos\macros\docker-compose.yml --profile core down
Move-Item d:\project\Marcos C:\tmp\macros_clone_for_filter_failed
Rename-Item d:\project\Marcos_old d:\project\Marcos
docker compose -f d:\project\Marcos\macros\docker-compose.yml --profile core up -d
```
