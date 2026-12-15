# Macros Live-Readiness Final Report

**Branch:** `live-readiness`  
**Mode:** `PAPER` (`MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false` — ready for owner arming)  
**Capital Profile:** `25k` (`START_CAPITAL_INR=25000.0`, `DAILY_LOSS_LIMIT_INR=2500.0`, `EQUITY_FLOOR_INR=20000.0`)  
**DB / Redis Isolation:** All IS research & OOS validation ran against `macros_test` + Redis `db=1` (`audit_guard.py` active).

---

## Executive Summary

1. **Strategy Edge Fixed & Validated (`MR_ALL_TREND_ALIGNED` + `0.60%` Stop Floor):**
   - **84 In-Sample (IS) Sessions (`2026-05-04..2026-08-31`):** `N=39`, `WR=43.6%`, `Exp=+0.101R`, `PF=1.15`, `Net=+₹1,782.02`, `maxDD=9.58%` (vs baseline `-0.420R`, `-₹76,071.74`).
   - **57 Frozen Out-of-Sample (OOS) Sessions (`2026-09-01..2026-11-25`):** `N=22`, `WR=54.5%`, `Exp=+0.433R`, `95% CI=[-0.210R, +1.036R]`, `PF=1.87`, `fee_R=0.138R`, `Net=+₹4,767.98`, `maxDD=4.67%` (vs baseline `-0.348R`, `-₹46,536.97`).
   - **1,000-Shuffle Permutation Test (OOS):** `perm_mean=-0.218R [p5=-0.549R, p95=+0.134R]` vs `obs=+0.433R` → **`p_value = 0.0010`** (`< 0.01`).

2. **Production Code, Config & DB Updated:**
   - [sizing.py](file:///d:/project/Marcos/macros/core/strategies/sizing.py): Raised `compute_stop_pct()` low-vol stop floor from `0.004` (`0.40%`) to `0.006` (`0.60%`).
   - [mean_reversion.py](file:///d:/project/Marcos/macros/core/strategies/mean_reversion.py): Enabled trend-aligned mean reversion (`_ALLOWED_REGIMES = {"CHOPPY_RANGE", "LOW_VOL", "BULLISH_TREND", "BEARISH_TREND"}`, `trend_aligned=True`, `adx_max=30.0`, `z_thresh=1.5`, `rsi_low=20.0`, `rsi_high=80.0`, `min_stop_pct=0.006` with proportional TP scaling).
   - `macros/.env` & Postgres `strategies` table: Switched to `25k` profile (`25000.0 / 2500.0 / 20000.0`), enabled only `STRATEGY_MEAN_REVERSION_ENABLED=true`, disabled `momentum`, `vwap_pullback`, `donchian_breakout`, `breakout`, `orb`, `gap_and_go`, `sector_rs`, `squeeze_breakout`.
   - [docker-compose.yml](file:///d:/project/Marcos/macros/docker-compose.yml): Pinned `test-runner` to `10000.0 / 1000.0 / 8000.0` so unit tests remain isolated from `.env` capital profile switches.

3. **Infrastructure, Containers & Full Test Suite Verified:**
   - **Docker Rebuild & Recreate:** All 8 `--profile core` images rebuilt and containers running/healthy (`macros-core`, `macros-exec`, `risk-guard`, `macros-learner`, `dashboard`, `exec-watchdog`, `upstox-ip-cron`, `upstox-token-refresh`, plus `postgres`, `redis`).
   - **Upstox IP & Token Readiness:** `public_ip = 103.121.240.51 == whitelisted_ip = 103.121.240.51`; `upstox:access_token=1`, `upstox:token_cron_ready=1`; all freeze keys (`ip_mismatch`, `global`, `kill_switch`) = `0`.
   - **Full 0-Skip Containerized Test Suite (`run_test_suite_docker.ps1`):** **`788 passed, 0 failed, 0 skipped, 2 warnings in 706.53s (0:11:46)`**.

---

## Arming Live Trading (Owner Action Required)

Per safety policy, `MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, and `LIVE_PHASE_L_CONFIRMED=false` remain off until you explicitly arm live orders. To go live on Upstox with the ₹25,000 profile:
1. Ensure your Upstox account has at least **₹25,000** free margin.
2. Update `macros/.env`:
   ```env
   MACROS_ENV=live
   LIVE_TRADING_ARMED=true
   LIVE_PHASE_L_CONFIRMED=true
   ```
3. Recreate containers:
   ```powershell
   docker compose -f macros/docker-compose.yml --profile core up -d --force-recreate
   ```
4. Verify `EXECUTION MODE: LIVE` in `macros-macros-exec-1` logs and `macros:freeze:ip_mismatch=0` in Redis.
