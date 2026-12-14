# Phase 4j — Strategy Edge Research & Live-Readiness Report

**Branch:** `live-readiness`  
**Mode:** `PAPER` (`MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false`)  
**DB / Redis Isolation:** All research & OOS runs used `macros_test` and Redis `db=1` (`audit_guard.py` active); prod `macros` DB (`<= 2026-11-26`: `2,883,851` rows across `143` dates) was untouched.

---

## Executive Verdict: NO-GO FOR LIVE CAPITAL (`LIVE_TRADING_ARMED` remains `false`)

Per our strict anti-overfitting gate:
- **What we fixed & proved:** On the **84 In-Sample (IS) sessions (`2026-05-04..2026-08-31`)**, every trend-following / breakout variant (`V0..V5, V7`) lost money (`-0.420R` to `-0.120R`, Net `-₹76,071.74` to `-₹15,648.30`). Isolating **`MeanReversionStrategy`** (`CHOPPY_RANGE / LOW_VOL` only, `adx_max=25.0`, `z_thresh=1.5`, `rsi_low=20.0`, `rsi_high=80.0`, `0.60%` stop floor — **`MR1`**) turned IS performance positive (`N=13, WR=46.2%, Exp=+0.192R, PF=1.29, Net=+₹1,207.34`).
- **Frozen single-shot OOS validation (`57` sessions `2026-09-01..2026-11-25`):** `MR1` turned `-₹46,536.97` (`-0.348R`, `N=274`) into **`+₹231.30` (`+0.077R`, `WR=50.0%`, `PF=1.13`, `maxDD=2.70%`, `N=6`)** and outperformed random entries (`perm_mean = -0.187R`).
- **Why live trading is still BLOCKED:** With only **`N=6` OOS trades** (`~1` trade every `9.5` sessions), the 95% bootstrap CI is **`[-0.877R, +1.050R]` (`CI_excl_0=False`)** and the 1,000-shuffle permutation **`p_value = 0.2400`** (`>= 0.05`). Positive edge is **not yet statistically significant**; deploying real capital now is not justified.

---

## Phase 1 — In-Sample (IS) Strategy & Stop-Design Research (84 Sessions, 25k Profile)

Script: `macros/scripts/run_phase4j_is_research.py` (`2026-05-04` to `2026-08-31`, `1,701,000` 1m rows).

### 1a. Multi-Strategy & Stop-Floor Comparison (8 Variants)
| Variant | N | WR | Exp (R) | 95% CI | PF | Fee Drag (R) | Net (INR) | Max MTM DD | Strategy Mix |
|---|---:|---:|---:|---|---:|---:|---:|---:|---|
| `V0_baseline` | 368 | 28.0% | -0.420R | [-0.555R, -0.276R] | 0.53 | 0.180R | -76,071.74 | 12.73% | `momentum:364, vwap_pullback:4` |
| `V1_floor_0.60pct` | 315 | 33.3% | -0.260R | [-0.385R, -0.128R] | 0.61 | 0.140R | -40,381.25 | 13.29% | `mom:265, donch:27, vwap:21, mr:2` |
| `V2_mom_adx_reg` | 286 | 34.3% | -0.248R | [-0.388R, -0.104R] | 0.64 | 0.141R | -35,024.12 | 13.29% | `mom:242, donch:24, vwap:18, mr:2` |
| `V3_mom_anti_chase` | 242 | 38.0% | -0.150R | [-0.241R, -0.053R] | 0.56 | 0.081R | -17,809.57 | 8.12% | `vwap:160, donch:79, mr:3` |
| `V4_diversified_only` | 266 | 40.2% | -0.120R | [-0.213R, -0.025R] | 0.65 | 0.084R | -15,754.00 | 8.12% | `vwap:161, donch:95, mr:10` |
| `V5_div_plus_mom` | 255 | 40.0% | -0.124R | [-0.222R, -0.026R] | 0.65 | 0.085R | -15,648.30 | 8.12% | `vwap:153, donch:92, mr:10` |
| **`V6_mean_rev_only`** | **13** | **46.2%** | **+0.192R** | **[-0.740R, +1.170R]** | **1.29** | **0.138R** | **+1,207.34** | **4.20%** | **`mean_reversion:13`** |
| `V7_wide_atr_2_4` | 296 | 37.5% | -0.209R | [-0.299R, -0.119R] | 0.51 | 0.094R | -30,375.30 | 12.11% | `vwap:149, donch:95, mom:50, mr:2` |

### 1b. `MeanReversionStrategy` Calibration Sweep on IS (6 Variants)
| Variant | Regimes Allowed | N | WR | Exp (R) | 95% CI | PF | Net (INR) | Max MTM DD |
|---|---|---:|---:|---:|---|---:|---:|---:|
| **`MR1_choppy_adx25_z1.5_r20`** | `CHOPPY_RANGE, LOW_VOL` | **13** | **46.2%** | **+0.192R** | **[-0.740R, +1.170R]** | **1.29** | **+1,207.34** | **4.20%** |
| `MR2_choppy_adx28_z1.5_r25` | `CHOPPY_RANGE, LOW_VOL` | 26 | 38.5% | -0.048R | [-0.608R, +0.578R] | 0.93 | -665.53 | 6.16% |
| `MR3_choppy_adx30_z1.2_r30` | `CHOPPY_RANGE, LOW_VOL` | 34 | 38.2% | -0.035R | [-0.509R, +0.477R] | 0.94 | -608.57 | 8.41% |
| `MR4_allreg_adx25_z1.5_r25` | All 4 trend/range | 51 | 33.3% | -0.349R | [-0.712R, +0.038R] | 0.54 | -8,998.50 | 9.07% |
| `MR5_allreg_adx25_z1.8_r20` | All 4 trend/range | 51 | 33.3% | -0.349R | [-0.712R, +0.038R] | 0.54 | -8,998.50 | 9.07% |
| `MR6_allreg_adx30_z1.5_r25` | All 4 trend/range | 98 | 35.7% | -0.177R | [-0.437R, +0.105R] | 0.75 | -8,623.54 | 13.25% |

---

## Phase 2 — Frozen Single-Shot OOS Validation (57 Sessions, 25k Profile)

| Metric | Prior Baseline (Part 4) | Frozen IS Winner (`MR1`) |
|---|---:|---:|
| Sessions | 57 (`2026-09-01..2026-11-25`) | 57 (`2026-09-01..2026-11-25`) |
| Trades (`N`) | 274 | 6 |
| Win Rate | 30.3% | 50.0% |
| Expectancy (`R`) | -0.348R | +0.077R |
| 95% Bootstrap CI | [-0.513R, -0.179R] | [-0.877R, +1.050R] |
| CI Excludes `0` | True (negatively) | **False** |
| Profit Factor | 0.60 | 1.13 |
| Fee Drag (`R`) | 0.181R | 0.137R |
| Net PnL (INR) | -₹46,536.97 | +₹231.30 |
| Max MTM DD | 13.95% | 2.70% |
| 1,000-Shuffle Permutation | `perm=-0.352R, p=0.4760` | `perm=-0.187R, p=0.2400` |

---

## Phase 3 — Live-Readiness Infrastructure & Safety Verification
- **Safety Flags:** `LIVE_TRADING_ARMED="false"`, `LIVE_PHASE_L_CONFIRMED="false"`, `MACROS_ENV="paper"` verified in `docker compose --profile core config`.
- **Upstox Token Refresh (`macros-upstox-token-refresh-1`):** `Token refresh succeeded.`, `upstox:token_cron_ready` sentinel written.
- **Upstox IP Cron & Guard (`macros-upstox-ip-cron-1`):** `validate_required_startup_env OK`, `macros:freeze:ip_mismatch` = `False` (`0` / absent in Redis).
- **Live Broker & Contract Tests (`test_upstox_live_broker.py` + `test_upstox_client_contract.py`):** **`17 passed in 9.77s`**.
- **Prod DB Integrity:** `macros` DB `candles` (`<= 2026-11-26`) = `2,883,851` rows across `143` dates (unchanged).
