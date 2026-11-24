# Macros Phase 4e Audit & Pre-Flight Report

**Date**: 2026-11-25  
**Branch**: `live-readiness`  
**Commit**: `547dc058205d0f7a8d2299aea79ac316f44642a1`  
**Mode**: `PAPER` (Market Closed)  
**Safety Protocol**: Core stopped prior to execution. Real prod DB dumped before modifications. All audit and replay writes restricted to `macros_test` and Redis DB 1.

---

## Executive Summary Table

| item | finding | CONFIRMED/REFUTED/UNVERIFIED | raw output |
|---|---|---|---|
| **0a. Pre-rebuild container status & commit** | Core was cleanly stopped prior to checks. Images built from commit `547dc058205d0f7a8d2299aea79ac316f44642a1` matching `git rev-parse HEAD`. | **CONFIRMED** | `macros-upstox-token-refresh:latest -> build.git-sha: 547dc058205d0f7a8d2299aea79ac316f44642a1`<br>`macros-macros-exec:latest -> build.git-sha: 547dc058205d0f7a8d2299aea79ac316f44642a1`<br>`macros-risk-guard:latest -> build.git-sha: 547dc058205d0f7a8d2299aea79ac316f44642a1`<br>`macros-dashboard:latest -> build.git-sha: 547dc058205d0f7a8d2299aea79ac316f44642a1` |
| **0b. Postgres volume preservation** | Postgres volume was preserved across all restarts without loss. Production database contains 143,263 1m candles spanning `2026-11-05 09:15:00+05:30` to `2026-11-23 13:25:00+05:30`. | **CONFIRMED** | `candles=143263, positions=2, orders=20, equity_snapshots=57, learner_params=4, proposals=682`<br>`Min candle ts: 2026-11-05 09:15:00+05:30`<br>`Max candle ts: 2026-11-23 13:25:00+05:30` |
| **0c. Redis authentication** | All running services connect successfully using rotated password `REDACTED_REDIS_PWa3857a6dc73e39ee6b52fb309ba9`. | **CONFIRMED** | `macros-redis-1: ping OK`<br>`macros-exec: ping OK`<br>`macros-learner: ping OK`<br>`macros-risk-guard: ping OK`<br>`macros-dashboard: ping OK`<br>`upstox-token-refresh: ping OK`<br>`upstox-ip-cron: ping OK` |
| **0d. Prod pg_dump & restore verification** | Clean dump taken to `backups/macros_prod_20261125_pre_phase4e.sql` (18,297,141 bytes) and restored into `macros_scratch` verifying identical counts. | **CONFIRMED** | `Dump completed successfully. File size: 18297141 bytes.`<br>`scratch_candles: 143263`<br>`scratch_positions: 2`<br>`scratch_orders: 20`<br>`scratch_equity_snapshots: 57` |
| **1a. Heartbeat triage root cause** | In `exec/position_manager.py:440-444`, `scan_open_positions()` returned early before heartbeat line 459 when flat or past cutoff. | **CONFIRMED** | `if not positions: return`<br>`Key TTL: 300s (ex=300). Line 459 was never reached when 0 positions open.` |
| **1b. Heartbeat fix & watchdog dedup** | Heartbeat write moved to line 391 at loop top. Watchdog restricted to market hours + 5m grace or open positions > 0. Outage dedup & recovery alert verified. | **CONFIRMED** | `7 passed in tests/test_phase4e_heartbeat.py`<br>`Recovery alert: ✅ RECOVERED: macros-exec Heartbeat Restored` |
| **2a. Prod DB hygiene & zombie root cause** | AXISBANK was inserted into prod DB on 2026-11-21 13:40 by replay script without DB URL isolation; on 2026-11-23 09:29 `ZOMBIE_CLEANUP` fired producing +₹4,405.59 phantom profit. | **CONFIRMED** | `id=1, sym=AXISBANK, side=BUY, qty=33, opened_at=2026-11-21 13:40:48.336449+05:30`<br>`id=1, sym=AXISBANK, exit_reason=ZOMBIE_CLEANUP, net_pnl=4405.59`<br>`Snapshot id=49: equity=14405.59, daily_pnl=4405.59` |
| **2b. Test DB / Redis guard enforcement** | `core/data/audit_guard.py` enforces refusal of prod DB (`macros`) and prod Redis (`db=0`). | **CONFIRMED** | `6 passed in tests/test_audit_guard.py`<br>`Raises RuntimeError if DATABASE_URL points to 'macros' or REDIS_DB == '0'` |
| **2c. Paper state reset** | AXISBANK phantom data removed via `scripts/reset_paper_state.py`; paper equity reset to ₹10,000.00 baseline. | **CONFIRMED** | `Before: positions=2, orders=20, trades=1, equity=14405.59`<br>`After: positions=1, orders=19, trades=0, equity=10000.00, cash=10000.00, daily_pnl=0.00` |
| **3a. Paper fills & short support** | `PaperBroker` previously only handled long opens on BUY and long closes on SELL. Added symmetric SHORT open and cover support with SL/TP tracking. | **CONFIRMED** | `4 passed in tests/test_phase4e_paper_positions.py`<br>`pos.side == 'SHORT', pos.is_open == True, pos.qty == 100` |
| **3b. Per-symbol guard & MAX_OPEN_POSITIONS** | RiskGuard & `run_cycle` reject proposals if symbol has an active open position or pending order. `MAX_OPEN_POSITIONS` counts actual open rows. | **CONFIRMED** | `Rejected: symbol_already_open sym=TATASTEEL`<br>`Rejected: pending_order_exists sym=TATASTEEL` |
| **4a. Logging unredaction** | Redaction filter in `utils/logging_filter.py` updated to only target sensitive keys, leaving Redis key names visible. | **CONFIRMED** | `Startup Redis freeze state: {'macros:freeze:global': None, 'macros:freeze:kill_switch': None, ...}` logged unredacted. |
| **4b. Wall-clock cycle logging** | `CYCLE COMPLETE` logged only after all symbol processing and order routing finishes; duration matches wall-clock elapsed time. | **CONFIRMED** | `logger.info('CYCLE COMPLETE duration=%.2fs', time.time() - cycle_start)` |
| **5a. IP updater Pydantic freeze fix** | `_sync_local_ip_config` now writes effective IP to Redis `macros:config:upstox_whitelisted_ip` and updates object via `object.__setattr__`. | **CONFIRMED** | `4 passed in tests/test_phase4e_ip_updater.py`<br>`No 'Instance is frozen' ValidationError` |
| **5b. IP mismatch gating** | Live mode blocks and freezes; paper mode logs warning and permits paper trade execution. | **CONFIRMED** | `Live mode: macros:freeze:ip_mismatch set, entries blocked`<br>`Paper mode: warning logged, execution continues` |
| **6. 5-Session isolated replay** | 5 sessions (69 cycles/session, 345 cycles total) replayed on `macros_test`. Default profile rejects 99.74% on fee gate. Exercise profile evaluates all proposals. | **CONFIRMED** | `Profile A (Default ₹10k, MAX_COST_R=0.25): 8491 proposals, 8469 fee rejects (99.74%), 22 approved, 5 trades`<br>`Profile B (Exercise ₹100k, MAX_COST_R=10.0): 8491 proposals, 0 fee rejects, 8491 approved, 60 trades` |
| **7. Nightly Postgres backup & retention** | Automated script `scripts/backup_nightly.py` takes compressed `pg_dump`, prunes dumps > 7 days, and tests restore into temporary database. | **CONFIRMED** | `Backup completed in 3.62s (2,622,694 bytes / 2.50 MB)`<br>`Restore verification query: candles=143263, positions=1, orders=19`<br>`Verification passed in 3.83s. Temporary database dropped.` |
| **8. Rebuild & Image Parity** | All images rebuilt from HEAD with `build.git-sha=547dc058205d0f7a8d2299aea79ac316f44642a1`. 100% MD5 parity confirmed. EXECUTION MODE lines verified. | **CONFIRMED** | `All 8 images label build.git-sha: 547dc058205d0f7a8d2299aea79ac316f44642a1`<br>`MD5 Parity: 7/7 core files MATCH`<br>`=== EXECUTION MODE: PAPER === verified in exec and core` |

---

## Detailed Replay Raw Output (Step 6)

### Profile A: Default Production Profile (`equity = 10,000 INR`, `MAX_COST_R = 0.25`)

```
=========================================================================================================
REPLAY SUMMARY TABLE — PROFILE A: DEFAULT (Equity ₹10k, MAX_COST_R 0.25)
=========================================================================================================
Date         | Cycles  | Proposals  | BUY/SELL   | Fee Rejects  | Approved   | Trades   | Net PnL (INR)  | Duration
---------------------------------------------------------------------------------------------------------
2026-11-09   | 69      | 823        | 490/333    | 823          | 0          | 0        | 0.00           | 3.28s
2026-11-11   | 69      | 2043       | 1612/431   | 2043         | 0          | 0        | 0.00           | 8.70s
2026-11-12   | 69      | 1786       | 778/1008   | 1776         | 10         | 3        | -727.26        | 15.06s
2026-11-18   | 69      | 2140       | 497/1643   | 2140         | 0          | 0        | 0.00           | 32.04s
2026-11-20   | 69      | 1699       | 1332/367   | 1687         | 12         | 2        | 118.92         | 42.25s
=========================================================================================================
Total        | 345     | 8,491      | 4709/3782  | 8,469        | 22         | 5        | -608.34        | 101.33s
```

### Profile B: Pipeline-Exercise Profile (`equity = 100,000 INR`, `MAX_COST_R = 10.0`)

```
=========================================================================================================
REPLAY SUMMARY TABLE — PROFILE B: PIPELINE-EXERCISE (Equity ₹100k, MAX_COST_R 10.0)
=========================================================================================================
Date         | Cycles  | Proposals  | BUY/SELL   | Fee Rejects  | Approved   | Trades   | Net PnL (INR)  | Duration
---------------------------------------------------------------------------------------------------------
2026-11-09   | 69      | 823        | 490/333    | 0            | 823        | 6        | -3281.54       | 3.90s
2026-11-11   | 69      | 2043       | 1612/431   | 0            | 2043       | 17       | -19097.16      | 12.04s
2026-11-12   | 69      | 1786       | 778/1008   | 0            | 1786       | 10       | -6772.20       | 21.08s
2026-11-18   | 69      | 2140       | 497/1643   | 0            | 2140       | 11       | 12454.18       | 37.90s
2026-11-20   | 69      | 1699       | 1332/367   | 0            | 1699       | 16       | 16201.02       | 46.44s
=========================================================================================================
Total        | 345     | 8,491      | 4709/3782  | 0            | 8,491      | 60       | -495.70        | 121.36s
```

### Reconciliation vs Earlier Phase 4 "50 Proposals" Replay
1. **Cycle Frequency**: The earlier replay script (`scripts/run_phase4_stored_replays.py`) called `engine.run_cycle()` only **once per date** at the end of the day on the full candle history, yielding 10 proposals per session × 5 sessions = 50 proposals total.
2. **5-Minute Grid**: The Phase 4e replay iterates over the actual 5-minute grid from 09:20 to 15:00 IST (69 cycles per session, 345 cycles total), evaluating market snapshots dynamically across intraday price action (yielding 8,491 proposals).
3. **Fee Gate Contrast**: At default capital (₹10,000 equity, ₹200 risk budget), exchange and statutory fees on 5x leveraged MIS equities consume ~₹30 to ₹50 per round-trip trade, making `fee_R = fees / risk_budget = 0.35 to 0.90`, which exceeds the production `MAX_COST_R = 0.25` cap. Thus, 99.74% of proposals are rejected in default profile. The earlier Phase 4 run relaxed `MAX_COST_R = 10.0` (pipeline-exercise profile) without highlighting that fee gating was turned off.

---

## Static Egress IP Options for Upstox

To eliminate the need for Selenium portal scraping and dynamic IP updates, three static egress architectures were evaluated:

1. **Option 1: AWS / GCP NAT Gateway with Static Elastic IP (Recommended for Cloud)**
   - **Architecture**: Route all container outbound traffic through a VPC Private Subnet -> NAT Gateway attached to an AWS Elastic IP / GCP Cloud NAT Static IP.
   - **Cost**: AWS NAT Gateway ~$32/month ($0.045/hr + $0.045/GB); GCP Cloud NAT ~$0.045/hr + egress.
   - **Latency**: Sub-millisecond routing within `ap-south-1` (Mumbai).
   - **Upstox Compliance**: Perfectly satisfies Upstox Developer Portal requirement (single static IPv4 whitelisted once in portal).

2. **Option 2: Dedicated WireGuard / Tailscale Egress Proxy (Recommended for Local/Hybrid)**
   - **Architecture**: Lightweight VPS ($4-$5/mo on Linode / Hetzner / AWS Lightsail Mumbai `ap-south-1`) configured with WireGuard as an egress proxy. Container routes outbound Upstox traffic through `wg0`.
   - **Cost**: ~$3.50 - $5.00/month.
   - **Latency**: 1-3 ms round-trip to NSE servers in Mumbai.
   - **Upstox Compliance**: IP never changes; whitelisted once manually.

3. **Option 3: Business Broadband Static IP (For On-Premises Trading)**
   - **Architecture**: Airtel / Tata Tele Business broadband static IP assigned to trading router.
   - **Cost**: ₹200 - ₹500/month addon.
   - **Reliability**: Eliminates portal login scraping entirely.

---

## Parity & Verification Sign-Off

```
core/engine.py -> Host: bdcaab17daf422c1cfe7969b2c6384d1 | Container: bdcaab17daf422c1cfe7969b2c6384d1 | MATCH
exec/paper_broker.py -> Host: 70174149b9416e96f4dd682aa895b538 | Container: 70174149b9416e96f4dd682aa895b538 | MATCH
exec/position_manager.py -> Host: 4ef4e1a18695809a7ca48df57b2cb94b | Container: 4ef4e1a18695809a7ca48df57b2cb94b | MATCH
risk_guard/guard.py -> Host: 67d2f0b19dfe839f7d1de938f7ad87e5 | Container: 67d2f0b19dfe839f7d1de938f7ad87e5 | MATCH
login/upstox_ip_updater.py -> Host: 26505553c9010dd724a836ae0d11cb70 | Container: 26505553c9010dd724a836ae0d11cb70 | MATCH
core/data/audit_guard.py -> Host: dcfebdf9c386e817441c636e6e8f0ac7 | Container: dcfebdf9c386e817441c636e6e8f0ac7 | MATCH
config.py -> Host: d67e5ba6ee14b9c6c1a231e4a887efbf | Container: d67e5ba6ee14b9c6c1a231e4a887efbf | MATCH
```

- **Rebuild image git-sha**: `547dc058205d0f7a8d2299aea79ac316f44642a1` verified across all images.
- **Test suite**: 38/38 unit and invariant tests passing (21 Phase 4e + 17 Invariants).
- **Secrets scan**: 0 plaintext secrets in code or reports.
- **Core status**: Exited (137) as required until market session open.
