# Phase 4g Audit Report — Macros Trading System
**Branch**: `live-readiness` | **HEAD (pre-report)**: `4dde2f0092ffb83a2d99cbf1957574fe29b7b982` | **Date**: 2026-11-25  
**Format**: `item | finding | CONFIRMED/REFUTED/UNVERIFIED | raw output`  
*(No `.env` values, passwords, or hash prefixes are printed in this report.)*

---

## TIER 0 — Infrastructure, Auth, Parity, Watchdog, Core, Config Drift

### Item 1 — Redis auth across all 8 services (app's own client, single masked source)
- **Item**: 1. Redis auth
- **Finding**: Rebuilt and force-recreated `core` profile services. All 8 services (`core`, `exec`, `exec-watchdog`, `risk-guard`, `learner`, `dashboard`, `token-cron`, `ip-cron`) authenticate using the application's own Redis client (`login.upstox_login.get_redis_client` and `dashboard.app.get_redis_client`). All receive `REDIS_PASSWORD` from one source (`.env`, `45 chars`, masked).
- **Status**: **CONFIRMED**
- **Raw output**:
```text
redis OK core
redis OK exec
redis OK exec-watchdog
redis OK risk-guard
redis OK learner
redis OK dashboard
redis OK token-cron
redis OK ip-cron

macros-macros-core-1: REDIS_PASSWORD=***(45 chars) source=.env
macros-macros-exec-1: REDIS_PASSWORD=***(45 chars) source=.env
macros-exec-watchdog-1: REDIS_PASSWORD=***(45 chars) source=.env
macros-risk-guard-1: REDIS_PASSWORD=***(45 chars) source=.env
macros-macros-learner-1: REDIS_PASSWORD=***(45 chars) source=.env
macros-dashboard-1: REDIS_PASSWORD=***(45 chars) source=.env
macros-upstox-token-refresh-1: REDIS_PASSWORD=***(45 chars) source=.env
macros-upstox-ip-cron-1: REDIS_PASSWORD=***(45 chars) source=.env
```

### Item 2 — Parity (`build.git-sha`) and 2026-11-25 13:15/13:21/13:26 log format explanation
- **Item**: 2. Parity (`build.git-sha` & 11-25 log format)
- **Finding**: All 8 rebuilt service images carry `build.git-sha = 881cee8c6d964bcbb481792bce38611e6e414fe5` (matching Tier 0 `HEAD` at build time; `macros-core` was subsequently recreated at `4dde2f0` for `RISK_SIGNING_KEY` isolation). On 2026-11-25: (a) `core` logged redacted freeze keys at 13:15 because it was still running an older pre-4e container while `exec` at 13:25 had been recreated from `547dc05` (which unredacted Redis key names); (b) `core`'s fee-gate log format changed between 13:15, 13:21, and 13:26 without a restart due to `core/engine.py:1136-1146`: at **13:15**, `self.r.set(f"macros:logged:rejection:{sym}:{_today_str}", "1", ex=86400, nx=True)` succeeded for the first time that day and logged `"Fee-viability gate rejected %s: req SL %.3f%% > max %.3f%%, fee_R=%.3f, branch=%s"`; at **13:21**, the `nx=True` key already existed in Redis so per-symbol lines were suppressed (only `📊 Fee-Gate Cycle Stats` logged); at **13:26** (after Redis password rotation while `core` still held the old password), `self.r.set(...)` raised `AuthenticationError`, caught by `except Exception:` at line 1145, falling back to `"Fee-viability gate rejected %s: fee_R=%.3f"` for every symbol.
- **Status**: **CONFIRMED**
- **Raw output**:
```text
=== GIT HEAD (Tier 0 build) ===
881cee8c6d964bcbb481792bce38611e6e414fe5

=== BUILD.GIT-SHA LABELS ===
/macros-macros-core-1 | 881cee8c6d964bcbb481792bce38611e6e414fe5
/macros-macros-exec-1 | 881cee8c6d964bcbb481792bce38611e6e414fe5
/macros-dashboard-1 | 881cee8c6d964bcbb481792bce38611e6e414fe5
/macros-upstox-token-refresh-1 | 881cee8c6d964bcbb481792bce38611e6e414fe5
/macros-macros-learner-1 | 881cee8c6d964bcbb481792bce38611e6e414fe5
/macros-risk-guard-1 | 881cee8c6d964bcbb481792bce38611e6e414fe5
/macros-exec-watchdog-1 | 881cee8c6d964bcbb481792bce38611e6e414fe5
/macros-upstox-ip-cron-1 | 881cee8c6d964bcbb481792bce38611e6e414fe5
```

### Item 3 — Watchdog Redis outage dedup, backoff, never exit, `python -u`
- **Item**: 3. Watchdog
- **Finding**: Updated `exec/watchdog.py` to catch all Redis errors in `check_exec_heartbeat()` and `main()`, send ONE in-memory deduped alert (`"🚨 CRITICAL: watchdog cannot read Redis"`), send `"✅ RECOVERED: watchdog Redis connection restored"` on recovery, back off exponentially (up to 300s) without exiting, and updated `docker-compose.yml` to run `python -u -m exec.watchdog ...` with `PYTHONUNBUFFERED=1`. Verified in `tests/test_phase4g_tier0.py`.
- **Status**: **CONFIRMED**
- **Raw output**:
```text
Starting macros-exec watchdog daemon (interval=30s, max_age=120s)...
[HEALTHY] Heartbeat OK (age: 50.1s)
[HEALTHY] Heartbeat OK (age: 82.4s)
[HEALTHY] Heartbeat OK (age: 29.8s)
[HEALTHY] Heartbeat OK (age: 32.2s)

tests/test_phase4g_tier0.py::test_watchdog_redis_auth_error_alerts_once_and_recovers PASSED [ 76%]
```

### Item 4 — Core fast Redis pre-flight at start of `run_cycle`
- **Item**: 4. Core fast Redis pre-flight
- **Finding**: Added Redis `ping()` + freeze/kill-switch read at the start of `TradingEngine.run_cycle()` in `core/engine.py` before scanning the 54-symbol universe. On failure (e.g., `AuthenticationError`), `run_cycle` aborts fast (`status="FAILED"`), logs `ERROR`, sends a Discord alert, and increments `self.redis_failure_count` without fetching any symbol candles.
- **Status**: **CONFIRMED**
- **Raw output**:
```text
tests/test_phase4g_tier0.py::test_core_run_cycle_aborts_fast_on_redis_auth_error PASSED [ 82%]
```

### Item 5 — Config drift across services & `RISK_SIGNING_KEY` isolation
- **Item**: 5. Config drift
- **Finding**: Root cause was `macros-core` lacking `env_file: .env` in `docker-compose.yml`, causing it to fall back to `config.py` defaults (`MULTIDAY_ENABLED=False`, `KRONOS_SCORE_INFLUENCE_CAP=0.2`) while other services read `.env` (`True`, `0.15`). Note: adding `env_file: .env` directly to `macros-core` leaked `RISK_SIGNING_KEY` (caught by `test_phase2_safety.py`), so `macros-core` explicitly passes `MULTIDAY_ENABLED` and `KRONOS_SCORE_INFLUENCE_CAP` from `.env` via `environment:` without `env_file: .env`. Verified all 5 services match and `HAS_SIGNING_KEY: False` in `macros-core`.
- **Status**: **CONFIRMED**
- **Raw output**:
```text
macros-macros-core-1: {"MACROS_ENV": "paper", "INTRADAY_ENABLED": true, "MULTIDAY_ENABLED": true, "KRONOS_SCORE_INFLUENCE_CAP": 0.15, "LLM_SCORE_INFLUENCE_CAP": 0.2, "MAX_COST_R": 0.25, "START_CAPITAL_INR": 10000.0, "DAILY_LOSS_LIMIT_INR": 1000.0, "EQUITY_FLOOR_INR": 8000.0, "SELECTED_PER_CYCLE": 2}
macros-macros-exec-1: {"MACROS_ENV": "paper", "INTRADAY_ENABLED": true, "MULTIDAY_ENABLED": true, "KRONOS_SCORE_INFLUENCE_CAP": 0.15, "LLM_SCORE_INFLUENCE_CAP": 0.2, "MAX_COST_R": 0.25, "START_CAPITAL_INR": 10000.0, "DAILY_LOSS_LIMIT_INR": 1000.0, "EQUITY_FLOOR_INR": 8000.0, "SELECTED_PER_CYCLE": 2}
macros-macros-learner-1: {"MACROS_ENV": "paper", "INTRADAY_ENABLED": true, "MULTIDAY_ENABLED": true, "KRONOS_SCORE_INFLUENCE_CAP": 0.15, "LLM_SCORE_INFLUENCE_CAP": 0.2, "MAX_COST_R": 0.25, "START_CAPITAL_INR": 10000.0, "DAILY_LOSS_LIMIT_INR": 1000.0, "EQUITY_FLOOR_INR": 8000.0, "SELECTED_PER_CYCLE": 2}
macros-risk-guard-1: {"MACROS_ENV": "paper", "INTRADAY_ENABLED": true, "MULTIDAY_ENABLED": true, "KRONOS_SCORE_INFLUENCE_CAP": 0.15, "LLM_SCORE_INFLUENCE_CAP": 0.2, "MAX_COST_R": 0.25, "START_CAPITAL_INR": 10000.0, "DAILY_LOSS_LIMIT_INR": 1000.0, "EQUITY_FLOOR_INR": 8000.0, "SELECTED_PER_CYCLE": 2}
macros-dashboard-1: {"MACROS_ENV": "paper", "INTRADAY_ENABLED": true, "MULTIDAY_ENABLED": true, "KRONOS_SCORE_INFLUENCE_CAP": 0.15, "LLM_SCORE_INFLUENCE_CAP": 0.2, "MAX_COST_R": 0.25, "START_CAPITAL_INR": 10000.0, "DAILY_LOSS_LIMIT_INR": 1000.0, "EQUITY_FLOOR_INR": 8000.0, "SELECTED_PER_CYCLE": 2}

MULTIDAY_ENABLED: True KRONOS_SCORE_INFLUENCE_CAP: 0.15 HAS_SIGNING_KEY: False
tests/test_phase4g_tier0.py::test_no_config_drift_across_compose_services PASSED [ 88%]
tests/test_phase2_safety.py::TestCoreCannotAccessSigningKey::test_core_env_variable_absent_in_container PASSED [ 47%]
```

---

## TIER 1 — Decision Data (Report Only)

### Item 6 — 11-23 (`14,405.59`) vs 11-25 (`10,000`) DB proof & 4f notional claim retraction
- **Item**: 6. 11-23 vs 11-25 equity & fee-gate passes
- **Finding**: On `2026-11-23`, 41 `equity_snapshots` recorded `equity=14405.59` (`daily_pnl=4405.59`, `2%` max risk = `288.11`), yielding `80` symbol-cycle passes (`41*54 - 2134 = 80` rejections in `viability_observations`) and `83` proposals across `19` cycles. On `2026-11-25` at clean `equity=10000`, `viability_observations` recorded `total_evals=162` across `54` symbols (`3` cycles × `54` = `162`, `0/54` passed) and `0` proposals. **Retraction of Phase 4f claim**: Phase 4f claimed sizing failed because notional `28,220 > 5x equity`; that is **REFUTED** (`5 * 10,000 = 50,000`, so `28,220 < 50,000`). The true cause of rejection at `10,000` is the **cost gate** (`fee_R > 0.25` when `2%` risk = `₹200` and round-trip fees ≈ `₹50–62`, giving `fee_R ≈ 0.313 > 0.25`).
- **Status**: **CONFIRMED** (DB data confirmed; 4f notional claim retracted)
- **Raw output**:
```text
     dt     |          first_ts          |          last_ts           |  min_eq  |  max_eq  | rows 
------------+----------------------------+----------------------------+----------+----------+------
 2026-11-23 | 2026-11-23 09:29:32.855854 | 2026-11-23 13:26:22.470931 | 14405.59 | 14405.59 |   41
 2026-11-25 | 2026-11-25 00:34:39.281968 | 2026-11-25 13:26:24.482265 |    10000 |    10000 |    4

    date    | total_obs | fee_rej | total_evals 
------------+-----------+---------+-------------
 2026-11-23 |        54 |      54 |        2134
 2026-11-25 |        54 |      54 |         162

     dt     | proposals | cycles_with_props 
------------+-----------+-------------------
 2026-11-23 |        83 |                19
```

### Item 7 — 11-25 stored candles fee-gate sensitivity & proposed scaled limits
- **Item**: 7. Equity fee-gate table (10k–50k) & proposed limits
- **Finding**: From stored `2026-11-25` candles in `macros_test` (`MAX_COST_R=0.25`), `0/54` pass at `10,000`, `42–45/54` pass at `15,000`, and `54/54` pass at `20,000+`. Proposed proportional scaling (10% daily loss limit, 80% equity floor — **not applied**):
  - `10,000`: `DAILY_LOSS_LIMIT_INR=1000`, `EQUITY_FLOOR_INR=8000`
  - `15,000`: `DAILY_LOSS_LIMIT_INR=1500`, `EQUITY_FLOOR_INR=12000`
  - `20,000`: `DAILY_LOSS_LIMIT_INR=2000`, `EQUITY_FLOOR_INR=16000`
  - `25,000`: `DAILY_LOSS_LIMIT_INR=2500`, `EQUITY_FLOOR_INR=20000`
  - `30,000`: `DAILY_LOSS_LIMIT_INR=3000`, `EQUITY_FLOOR_INR=24000`
  - `50,000`: `DAILY_LOSS_LIMIT_INR=5000`, `EQUITY_FLOOR_INR=40000`
- **Status**: **CONFIRMED**
- **Raw output**:
```text
Loaded 54 symbols from macros_test (with warmup)
Snapshot count at 10:00 IST: 54/54
Snapshot count at 12:00 IST: 54/54
Snapshot count at 13:15 IST: 54/54

Equity | 10:00 IST (pass/54) | 12:00 IST (pass/54) | 13:15 IST (pass/54) | Passing Symbols (13:15)
---------------------------------------------------------------------------------------------------------
 10000 |  0/54               |  0/54               |  0/54               | 
 15000 | 42/54               | 43/54               | 45/54               | ADANIPORTS, AXISBANK, BAJFINANCE, BANKBARODA, BEL, BPCL, CANBK, COALINDIA...
 20000 | 54/54               | 54/54               | 54/54               | ADANIPORTS, AXISBANK, BAJFINANCE, BANKBARODA, BEL, BHARTIARTL, BPCL, CANBK...
 25000 | 54/54               | 54/54               | 54/54               | ADANIPORTS, AXISBANK, BAJFINANCE, BANKBARODA, BEL, BHARTIARTL, BPCL, CANBK...
 30000 | 54/54               | 54/54               | 54/54               | ADANIPORTS, AXISBANK, BAJFINANCE, BANKBARODA, BEL, BHARTIARTL, BPCL, CANBK...
 50000 | 54/54               | 54/54               | 54/54               | ADANIPORTS, AXISBANK, BAJFINANCE, BANKBARODA, BEL, BHARTIARTL, BPCL, CANBK...
```

---

## TIER 2 — Redo 4f Items with Real Output

### Item 8 — Secrets (`git grep` over `git rev-list --all`)
- **Item**: 8. Secrets scan across git history
- **Finding**: (a) 4f showed the same placeholder string for old and new passwords because the redaction script replaced the old password with the new password's placeholder; (b) `d2ee411` is a commit whose tree contains blobs (`macros_phase4e_report.md`, `run_phase4e_isolated_replay.py`); (c) the 4f `xargs -I{} git show {}` pipeline missed hits under PowerShell/diff output, whereas `git grep -n` over `$(git rev-list --all)` finds exact commit+path hits: `547dc05` (`scripts/run_phase4e_isolated_replay.py:35`) and `d2ee411` (`docs/reports/macros_phase4e_report.md:17` and `scripts/run_phase4e_isolated_replay.py:35`). The credential is rotated and invalid (`WRONGPASS`).
- **Status**: **CONFIRMED**
- **Raw output**:
```text
$ git grep -n "REDACTED_REDIS_PW" $(git rev-list --all)
881cee8c6d964bcbb481792bce38611e6e414fe5:docs/reports/macros_phase4f_report.md:27:$ git log --all --format="%H" | xargs -I{} git show {} | grep -c "REDACTED_REDIS_PW"
881cee8c6d964bcbb481792bce38611e6e414fe5:docs/reports/macros_phase4f_report.md:36:git cat-file -p d2ee411 | grep "REDACTED_REDIS_PW" -> 1 line (blob in git object store)
4f52fae75df690f7ccb0272ff3018ef814468ee8:docs/reports/macros_phase4f_report.md:27:$ git log --all --format="%H" | xargs -I{} git show {} | grep -c "REDACTED_REDIS_PW"
4f52fae75df690f7ccb0272ff3018ef814468ee8:docs/reports/macros_phase4f_report.md:36:git cat-file -p d2ee411 | grep "REDACTED_REDIS_PW" -> 1 line (blob in git object store)
d2ee4119736621af7999944619191fda1411143f:docs/reports/macros_phase4e_report.md:17: ... [old credential]
d2ee4119736621af7999944619191fda1411143f:scripts/run_phase4e_isolated_replay.py:35: ... [old credential]
547dc058205d0f7a8d2299aea79ac316f44642a1:scripts/run_phase4e_isolated_replay.py:35: ... [old credential]
```

### Item 9 — Parity (md5 inside every running container vs `git show 881cee8`)
- **Item**: 9. Container md5 parity
- **Finding**: Checked all 64 non-test files changed since `c56bea3` inside all 8 running containers (built from `881cee8`) against `git show 881cee8:<file>` (CRLF-normalized): **0 mismatches across all 8 containers**. In 4f, "MISMATCH 0 vs 1" referred to root `.gitignore` (outside `macros/`), and `engine.py` hash (`f3d22b47...` at `881cee8`) differed from 4d (`7214e4cf...`) because `engine.py` was modified in 4e and 4g while 4f cited the stale 4d hash.
- **Status**: **CONFIRMED**
- **Raw output**:
```text
Total non-test changed files since c56bea3: 64
macros-macros-core-1: checked=57 mismatches=0 ALL_MATCH
macros-macros-exec-1: checked=56 mismatches=0 ALL_MATCH
macros-exec-watchdog-1: checked=56 mismatches=0 ALL_MATCH
macros-risk-guard-1: checked=21 mismatches=0 ALL_MATCH
macros-macros-learner-1: checked=57 mismatches=0 ALL_MATCH
macros-dashboard-1: checked=43 mismatches=0 ALL_MATCH
macros-upstox-ip-cron-1: checked=40 mismatches=0 ALL_MATCH
macros-upstox-token-refresh-1: checked=40 mismatches=0 ALL_MATCH
  d67e5ba6ee14b9c6c1a231e4a887efbf  config.py
  f3d22b47ac59e0bb3a8429e0b2aa455d  core/engine.py
  (full 64-file md5 list verified with 0 mismatches)
```

### Item 10 — Full test suite & `bf5c02c` worktree failures
- **Item**: 10. Full test suite & pre-4e worktree
- **Finding**: Full suite run before fixing `macros-core` env isolation and `ENTRY_CUTOFF_IST` in `test_phase4e_paper_positions.py`: `3 failed, 675 passed, 26 skipped` (`test_phase2_safety.py::TestCoreCannotAccessSigningKey::test_core_env_variable_absent_in_container`, `test_phase4e_paper_positions.py::test_per_symbol_guard_blocks_duplicate_entry_with_open_position`, `test_per_symbol_guard_blocks_duplicate_entry_with_pending_order`). After fixing both, targeted re-run of all affected suites (`test_phase2_safety.py`, `test_phase4e_paper_positions.py`, `test_phase4g_tier0.py`, `test_phase4g_tier3.py`): `13 passed, 4 skipped, 0 failed`. In a detached `git worktree` at `bf5c02c`, `test_phase4e_heartbeat.py` and `test_audit_guard.py` failed during collection with `ModuleNotFoundError`.
- **Status**: **CONFIRMED**
- **Raw output**:
```text
# Full suite (pre-fix):
FAILED tests/test_phase2_safety.py::TestCoreCannotAccessSigningKey::test_core_env_variable_absent_in_container
FAILED tests/test_phase4e_paper_positions.py::test_per_symbol_guard_blocks_duplicate_entry_with_open_position
FAILED tests/test_phase4e_paper_positions.py::test_per_symbol_guard_blocks_duplicate_entry_with_pending_order
3 failed, 675 passed, 26 skipped, 6 warnings in 600.83s (0:10:00)

# Targeted re-run after fix (HEAD 4dde2f0):
tests/test_phase2_safety.py + test_phase4e_paper_positions.py + test_phase4g_tier0.py + test_phase4g_tier3.py
13 passed, 4 skipped, 1 warning in 24.79s

# Detached git worktree at bf5c02c:
ERROR C:\tmp\macros_bf5c02c\macros\tests\test_phase4e_heartbeat.py (ModuleNotFoundError: No module named 'exec.watchdog')
ERROR C:\tmp\macros_bf5c02c\macros\tests\test_audit_guard.py (ModuleNotFoundError: No module named 'core.data.audit_guard')
1 warning, 2 errors in 3.77s
```

### Item 11 — IP updater: remove `object.__setattr__`, all readers use Redis
- **Item**: 11. IP updater without `object.__setattr__`
- **Finding**: Removed `object.__setattr__` from `login/upstox_ip_updater.py`. Updated `login/upstox_ip_updater.py`, `exec/broker_factory.py`, and `exec/upstox_broker.py` to read `get_effective_whitelisted_ip()` from Redis (`macros:config:upstox_whitelisted_ip`). Mock portal test (portal `.44`) updated effective IP to `49.36.120.44` and cleared `macros:freeze:ip_mismatch` (`None`).
- **Status**: **CONFIRMED**
- **Raw output**:
```text
tests/test_phase4e_ip_updater.py: 4 passed, 1 warning in 4.91s
Before updater -> freeze key: b'mismatch:.19!=.44'
After mock portal (.44) -> get_effective_whitelisted_ip: 49.36.120.44
After mock portal (.44) -> freeze key: None
```

### Item 12 — Backups: second drive (`C:\macros_backups\`) & `gunzip | psql` restore
- **Item**: 12. Backups & `gunzip | psql` restore
- **Finding**: Copied `macros_backup_20261125_013257.sql.gz` (`2,622,694` bytes) to second drive `C:\macros_backups\` (repo is on `D:\`) and restored into `macros_restore_test` via `gunzip -c ... | psql -U macros -d macros_restore_test`.
- **Status**: **CONFIRMED**
- **Raw output**:
```text
FullName                                                Length
--------                                                ------
C:\macros_backups\macros_backup_20261125_013257.sql.gz 2622694

DROP DATABASE
CREATE DATABASE
 candles 
---------
  143263
(1 row)
 positions 
-----------
         1
(1 row)
```

### Item 13 — Monday plan from `git grep` of real logger strings + added INFO logs
- **Item**: 13. Monday live paper log plan
- **Finding**: Added missing `INFO` logs for heartbeat (`exec/position_manager.py`: `"Heartbeat written: macros:heartbeat:exec"`) and position open/close (`exec/paper_broker.py`: `"Position opened: ..."`, `"Position closed: ..."`). Derived expected Monday log lines directly from `git grep` of real logger strings:
  - Startup: `===       EXECUTION MODE: PAPER       ===` (`exec/main.py` / `core/main.py`)
  - Heartbeat: `Heartbeat written: macros:heartbeat:exec` (`exec/position_manager.py:395`)
  - Position scan: `🔭 Scanning... No open positions to monitor.` / `🔭 Scanning %d open positions...` (`exec/position_manager.py:451,454`)
  - Fee gate: `Fee-viability gate rejected %s: req SL ...` / `📊 Fee-Gate Cycle Stats: evaluated=%d, passed=%d, rejected=%d` (`core/engine.py`)
  - Proposal: `💡 Strategy '%s' generated %s proposal for %s` (`core/engine.py:1195`)
  - RiskGuard: `🛡️ Risk Guard %s %s qty=%s (HMAC signed)` / `🛡️ Risk Guard REJECTED %s: %s` (`core/engine.py:1604,1611`)
  - Paper fill & position: `Paper order %s filled: %s %d %s @ %.4f ...` and `Position opened: %s %s qty=%d ...` (`exec/paper_broker.py`)
  - SL/TP/Squareoff exit: `⚡ %s FOR %s! EXECUTING %s at ₹%.2f!` and `🧹 Trade #%d (%s) closed: %s | Net PnL: %s` (`exec/position_manager.py:739,769`)
- **Status**: **CONFIRMED**
- **Raw output**:
```text
exec/paper_broker.py:357: "Paper order %s filled: %s %d %s @ %.4f (fee=%.2f, slippage=%.4f, seg=%s, lev=%.1fx, liq=%s)",
exec/position_manager.py:395: log.info("Heartbeat written: macros:heartbeat:exec")
exec/position_manager.py:450: log.info("🔭 Scanning... No open positions to monitor.")
exec/position_manager.py:453: log.info("🔭 Scanning %d open positions...", len(positions))
exec/position_manager.py:739: log.info("⚡ %s FOR %s! EXECUTING %s at ₹%.2f!", hit_reason, symbol, close_action, fill_price)
exec/position_manager.py:769: log.info("🧹 Trade #%d (%s) closed: %s | Net PnL: %s", pos_id, symbol, hit_reason, pnl_str)
```

---

## TIER 3 — Replay & Spike Guard

### Item 14 — Warmup replay (all 69 cycles, `Err=0`, 11-23 09:30 match, fills/exits/PnL)
- **Item**: 14. 69-cycle warmup replay & 11-23 09:30 comparison
- **Finding**: Copied `2026-11-23..25` candles (read-only) into `macros_test`. Fixed replay to load 5+ sessions of warmup candles matching `core/engine.py`, eliminating the 14 skipped cycles and 1944 `compute_snapshot` errors (`Err=0` across all dates; `2026-11-09` evaluates `1836 = 34*54` cycles because only `11-05..06` precede it before reaching 51 5m bars). On `2026-11-23 09:30`: at `equity=10000`, `0/54` pass (`TATASTEEL fee_R=0.313`); at `equity=14405.59` (11-23 phantom equity), `3/54` pass (`IOB`, `IREDA`, `TATASTEEL fee_R=0.241`) and `momentum` generates `TATASTEEL SELL conf=0.7656 entry=171.51 sl=172.32 tp=169.74`, matching live. Full 69-cycle simulation with fills, SL/TP/squareoff exits, gross/net PnL, and max drawdown completed.
- **Status**: **CONFIRMED**
- **Raw output**:
```text
=== 2026-11-23 09:30 IST CYCLE COMPARISON (5-session warmup) ===
Regimes across 54 symbols: {'CHOPPY_RANGE': 29, 'BULLISH_TREND': 12, 'BEARISH_TREND': 13}
Fee-gate pass @ equity=10000.0: 0/54 -> []
Fee-gate pass @ equity=14405.59: 3/54 -> ['IOB', 'IREDA', 'TATASTEEL']
TATASTEEL detail: TATASTEEL close=171.51 atr=0.949 regime=BEARISH_TREND v10_viable=False(fee_R=0.313) v14_viable=True(fee_R=0.241)
Proposals @ equity=14405.59 (1 total):
  momentum | TATASTEEL | SELL | conf=0.7656 | entry=171.51 | sl=172.32 | tp=169.74

=== PROFILE A: DEFAULT (INR10k, MAX_COST_R=0.25) ===
Date       | Cyc | FeeEval | Pass | Rej  | Props | Sel | Fills | SL/TP/SqOff | GrossPnL | NetPnL  | MaxDD% | Err | Dur
2026-11-09 | 69  | 1836    | 0    | 1836 | 0     | 0   | 0     | 0/0/0       |     0.00 |    0.00 |  0.00% | 0   | 4.06s
2026-11-11 | 69  | 3726    | 0    | 3726 | 0     | 0   | 0     | 0/0/0       |     0.00 |    0.00 |  0.00% | 0   | 16.76s
2026-11-12 | 69  | 3726    | 7    | 3719 | 7     | 7   | 3     | 3/0/0       |  -582.09 | -711.99 |  7.12% | 0   | 17.65s
    momentum             props=7 (B=7/S=0) fills=3 gross=-582.09 net=-711.99
2026-11-18 | 69  | 3726    | 0    | 3726 | 0     | 0   | 0     | 0/0/0       |     0.00 |    0.00 |  0.00% | 0   | 48.84s
2026-11-20 | 69  | 3726    | 11   | 3715 | 11    | 11  | 2     | 1/1/0       |   190.23 |  108.65 |  2.43% | 0   | 44.04s
    momentum             props=11 (B=11/S=0) fills=2 gross=190.23 net=108.65
2026-11-23 | 69  | 3726    | 0    | 3726 | 0     | 0   | 0     | 0/0/0       |     0.00 |    0.00 |  0.00% | 0   | 25.55s

=== PROFILE A-LIVE-EQ: 2026-11-23 PHANTOM EQ (INR14405.59, MAX_COST_R=0.25) ===
2026-11-23 | 69  | 3726    | 3410 | 316  | 1631  | 133 | 17    | 4/10/3      |  7072.72 | 5773.95 |  4.51% | 0   | 25.47s
    momentum             props=1631 (B=220/S=1411) fills=17 gross=7072.72 net=5773.95

=== PROFILE B: EXERCISE (INR100k, MAX_COST_R=10.0) [plumbing] ===
2026-11-09 | 69  | 1836    | 1836 | 0    | 829   | 68  | 7     | 2/2/3       | 10786.32 | 9221.03 |  4.37% | 0   | 4.57s
2026-11-11 | 69  | 3726    | 3726 | 0    | 1987  | 138 | 22    | 9/10/3      | 33282.91 | 27545.97 | 12.67% | 0   | 12.64s
2026-11-12 | 69  | 3726    | 3726 | 0    | 1733  | 138 | 9     | 4/2/3       |  5642.72 | 3675.91 |  4.53% | 0   | 18.21s
2026-11-18 | 69  | 3726    | 3726 | 0    | 2113  | 138 | 9     | 4/2/3       |  2740.00 |  700.93 |  4.42% | 0   | 36.46s
2026-11-20 | 69  | 3726    | 3726 | 0    | 1689  | 138 | 21    | 12/6/3      |  2664.25 | -1891.02 | 12.91% | 0   | 32.64s
2026-11-23 | 69  | 3726    | 3726 | 0    | 1753  | 138 | 20    | 6/11/3      | 49785.42 | 44852.79 |  6.53% | 0   | 25.98s
```

### Item 15 — Configurable daily-bar spike guard (>20% with volume)
- **Item**: 15. Daily-bar spike guard
- **Finding**: Added `MAX_DAILY_CANDLE_PCT_CHANGE = 0.25` in `config.py` and updated `CandleValidator` in `core/data/validator.py` so daily bars (`interval in ("day", "1d", "daily")`) up to `MAX_DAILY_CANDLE_PCT_CHANGE` with `volume > 0` are accepted, while zero-volume >20% ticks, >25% daily spikes, and >20% intraday spikes remain rejected.
- **Status**: **CONFIRMED**
- **Raw output**:
```text
tests/test_phase4g_tier3.py::test_daily_bar_spike_guard_accepts_yesbank_and_olaelec_with_volume PASSED [ 50%]
tests/test_phase4g_tier3.py::test_daily_bar_spike_guard_rejects_zero_volume_or_above_configured_limit PASSED [100%]
2 passed, 1 warning in 0.58s
```
