# Phase 4i — Part 4 Report (Items 9–12 & Sample-Size Amendment)

**Branch:** `live-readiness`  
**Mode:** `PAPER` (`MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false`)  
**DB / Redis Isolation:** All audits and replays ran strictly against `macros_test` and Redis `db=1` (`audit_guard.py` active).

---

## Plain Verdict

> **NO-GO FOR LIVE CAPITAL.** On 57 out-of-sample (OOS) regular NSE sessions (`2026-09-01` to `2026-11-25`) at the 25,000 INR profile with frozen config, real `RiskGuard` + `PaperBroker`, `5x` leverage cap, next-bar-open fills, `0.05%` slippage, SL-first intrabar resolution, and verified `exec/fees.py`:
> - **OOS Expectancy is statistically significantly negative:** `-0.348R` (`95% CI = [-0.513R, -0.179R]`, excludes `0`), `N=274`, `WR=30.3%`, `PF=0.60`, `Net=-₹46,536.97` (`Gross=-₹22,324.62`, `Fees=₹24,212.35`), `maxDD=13.95%`.
> - **No alpha over random entries:** 1,000-shuffle permutation baseline (matched time-of-day, side mix, SL%/TP% distribution) yields `perm_mean = -0.352R` (`p_value = 0.4760`). Do-nothing (`0R`, `₹0` fees) outperforms by `+₹46,536.97`.
> - **Stop-design variants do not rescue edge:** All 5 OOS variants (`baseline_0.40pct`, `atr_1.5x`, `atr_2.0x`, `atr_3.0x`, `floor_0.60pct`) remain negative (`-0.348R` to `-0.048R`, Net `-₹46,537` to `-₹4,810`).

---

## Item 9 — Test DB Audit & Holiday / Gap Exclusion
- **Script:** `macros/scripts/audit_and_backfill_part4.py`
- **Universe:** `54` NSE `EQUITY` symbols (`DEFAULT_ACTIVE_INSTRUMENTS` filtered to `segment='EQUITY'`).
- **`macros_test` inventory:** `2,880,823` 1m candles across `143` distinct dates (`2026-05-04` to `2026-11-26`).
- **Excluded short/special/incomplete sessions (2):**
  - `2026-11-08`: `syms=54, bars=70..70, window=14:20..15:29` (Muhurat Trading special session).
  - `2026-11-26`: `syms=49, bars=340..375, window=09:15..15:29` (partial last day).
- **Clean regular sessions:** **`141`** (`2026-05-04` to `2026-11-25`), `0` incomplete regular sessions (`54/54` symbols, `375/375` bars per day). No backfill needed.
- **Prod DB untouched check (`macros`, `<= 2026-11-26`):** `2,883,851` rows across `143` dates before and after Item 9 (`0` rows modified).

---

## Item 10 — Walk-Forward OOS Results (Frozen Config, 25k Profile)
- **Script:** `macros/scripts/run_phase4i_part4_walkforward.py`
- **Chronological 60/40 split:** IS = `84` sessions (`2026-05-04..2026-08-31`) | **OOS = `57` sessions (`2026-09-01..2026-11-25`)**. Parameters frozen from `core` effective settings (`MULTIDAY_ENABLED=True`, `STRATEGY_ORB_ENABLED=False`, `KRONOS_ENABLED=False`, `MOMENTUM_BUY_REGIME_GATE=False`).

| Scope | N | WR | Exp (R) | 95% Bootstrap CI (2,000 resamples) | CI Excl. 0 | PF | Fee Drag (R) | Net (INR) | Max MTM DD |
|---|---:|---:|---:|---|:---:|---:|---:|---:|---:|
| **Overall OOS** | **274** | **30.3%** | **-0.348R** | **[-0.513R, -0.179R]** | **True** | **0.60** | **0.181R** | **-46,536.97** | **13.95%** |
| `momentum` | 272 | 30.1% | -0.347R | [-0.516R, -0.185R] | True | 0.60 | 0.181R | -46,346.17 | — |
| `vwap_pullback` | 2 | 50.0% | -0.408R | [-1.235R, +0.419R] | False | 0.50 | 0.166R | -190.80 | — |
| `donchian_breakout` | 0 | 0.0% | +0.000R | [+0.000R, +0.000R] | False | 0.00 | 0.000R | +0.00 | — |
| `mean_reversion` | 0 | 0.0% | +0.000R | [+0.000R, +0.000R] | False | 0.00 | 0.000R | +0.00 | — |
| `squeeze_breakout` | 0 | 0.0% | +0.000R | [+0.000R, +0.000R] | False | 0.00 | 0.000R | +0.00 | — |

---

## Item 11 — Baselines & OOS Breakdowns
- **1,000-Shuffle Random-Entry Permutation Baseline** (matched OOS time-of-day, side mix, SL%/TP%):
  - `perm_mean = -0.352R` (`[p5 = -0.468R, p95 = -0.228R]`) vs `obs = -0.348R` -> **`p_value = 0.4760`**.
- **Do-Nothing Benchmark:** `N=0 | Exp=+0.000R | Fees=₹0.00 | Net=+₹0.00 | maxDD=0.00%`.
- **By Regime:**
  - `BEARISH_TREND`: `N=125 | WR=27.2% | Exp=-0.448R | 95%CI=[-0.672R, -0.204R] | Net=-27,585.37`
  - `BULLISH_TREND`: `N=141 | WR=34.0% | Exp=-0.217R | 95%CI=[-0.458R, +0.031R] | Net=-14,804.85`
  - `CHOPPY_RANGE`: `N=7 | WR=0.0% | Exp=-1.311R | 95%CI=[-1.313R, -1.310R] | Net=-4,388.91`
  - `RISK_OFF`: `N=1 | WR=100.0% | Exp=+0.497R | 95%CI=[+0.497R, +0.497R] | Net=+242.16`
- **By Time-of-Day (IST):**
  - `09:20-11:00`: `N=189 | WR=30.7% | Exp=-0.343R | 95%CI=[-0.545R, -0.132R] | Net=-31,521.41`
  - `11:00-13:30`: `N=62 | WR=35.5% | Exp=-0.232R | 95%CI=[-0.581R, +0.131R] | Net=-7,078.48`
  - `13:30-15:00`: `N=23 | WR=13.0% | Exp=-0.697R | 95%CI=[-1.019R, -0.354R] | Net=-7,937.08`
- **By ATR% Tertiles:**
  - `Low (<=0.27%)`: `N=92 | WR=30.4% | Exp=-0.329R | 95%CI=[-0.586R, -0.046R] | Net=-14,730.83`
  - `Mid (<=0.39%)`: `N=91 | WR=29.7% | Exp=-0.377R | 95%CI=[-0.678R, -0.069R] | Net=-16,960.74`
  - `High (>0.39%)`: `N=91 | WR=30.8% | Exp=-0.338R | 95%CI=[-0.629R, -0.031R] | Net=-14,845.40`

---

## Item 12 — OOS Stop-Design Comparison (Report-Only, `K=5` Variants)

| Variant | N | WR | Exp (R) | 95% CI | PF | Fee Drag (R) | Net (INR) | Max MTM DD |
|---|---:|---:|---:|---|---:|---:|---:|---:|
| `baseline_0.40pct` | 274 | 30.3% | -0.348R | [-0.513R, -0.179R] | 0.60 | 0.181R | -46,536.97 | 13.95% |
| `atr_1.5x` | 225 | 34.2% | -0.238R | [-0.422R, -0.040R] | 0.73 | 0.169R | -22,884.41 | 11.74% |
| `atr_2.0x` | 210 | 36.7% | -0.176R | [-0.342R, +0.007R] | 0.76 | 0.148R | -17,197.98 | 11.53% |
| `atr_3.0x` | 205 | 37.1% | -0.141R | [-0.287R, +0.015R] | 0.74 | 0.126R | -13,993.93 | 10.85% |
| `floor_0.60pct` | 217 | 39.2% | -0.048R | [-0.217R, +0.127R] | 0.92 | 0.137R | -4,809.95 | 11.75% |

- **Multiple-testing caveat:** `K=5` variants tested on the same 57 OOS sessions -> Bonferroni `alpha = 0.01` (`|z| >= 2.576`). No variant achieves positive expectancy or positive Net PnL.

---

## Sample-Size Amendment
- **Measured OOS `std_R`:** `1.411R`, **`trades/session`:** `4.81` (`274 / 57`).
- **Required `N` for `±0.10R` 95% CI half-width:** `N = 766` trades (`~160` sessions).
- **Required `N` for `80%` power at `alpha=0.05` (`+0.10R`):** `N = 1,562` trades (`~325` sessions).
- **Is 141 clean sessions (`~677` trades) sufficient?** **`False`** for both (`CI_reached=False, Power80_reached=False`), though the OOS `-0.348R` loss is already statistically significant (`95% CI [-0.513R, -0.179R]`).
