# Signal Timeframe & Execution Hardening Design Specification

**Document Version:** 1.0.0  
**Date:** 2026-10-30  
**Branch:** `fix/data-integrity-and-timeframe`  
**Status:** IMPLEMENTED & TESTED (27/27 automated unit/integration tests passing)

---

## 1. Executive Summary

This specification documents the mathematical models, algorithmic controls, and architectural safeguards implemented across Phases A, B, and C in response to the `docs/reports/tp_sl_data_audit.md` findings.

### Primary Problems Solved

1. **Synthetic Data Contamination (Audit F-02, F-04):**  
   - Fallback random-walk candles in paper/live are strictly eliminated.
   - Any API or feed failure immediately halts trading, sets a 5-minute Redis freeze flag (`macros:freeze:data_feed`), dispatches a Discord alert, and skips the cycle.
   - All proposals now carry explicit provenance (`source="upstox_live"`, `"upstox_hist"`, or `"synthetic"`). Allocator and RiskGuard reject non-live proposals when `MACROS_ENV != "dev"`.

2. **Poisoned Redis Market Quotes (Audit F-03):**  
   - `PaperBroker` no longer writes execution fills to `candles:5m:{symbol}` in Redis.
   - Market data feeds are solely populated by the real Upstox ingestion engine.
   - Maximum active quote age reduced from 600s to 60s (`ACTIVE_QUOTE_MAX_AGE_SEC = 60`). Stale ticks trigger temporary suspension of SL/TP evaluation and emit Discord alerts.

3. **Reward:Risk Compression & Cap Breaches (Audit F-01, F-05):**  
   - **Fee-floor widening removed:** `compute_sl_tp` no longer artificially widens stop distances to satisfy fee targets.
   - **Post-fill SL/TP re-anchoring:** Slippage shifts both entry fill and stop/target prices by the same delta, preserving the planned $R:R \ge 2.0$ ratio to the penny.
   - **Worst-case slippage sizing:** Position sizing evaluates lot quantity using $P_{\text{worst}} = P_{\text{entry}} \times (1 + \text{slippage})$, preventing post-fill risk from exceeding `MAX_RISK_PER_TRADE_PCT`.

4. **Multi-Timeframe Architecture (5m / 15m) & Pre-Screen:**  
   - Session-aligned resampling anchored to 09:15 IST origin (`09:15`, `09:30`, `09:45`, `10:00`).
   - In-progress bars strictly excluded from indicator calculation.
   - Fee-viability pre-screen gate rejects symbols where transaction costs exceed $0.25R$ of natural ATR volatility before running strategies.
   - Optimizer parameter bounds locked to safe operating ranges with statutory $R:R \ge 2.0$ constraint enforcement.

---

## 2. Mathematical Formulations

### 2.1 Fee-Viability Pre-Screen (Phase C3)

To ensure trading viability without distorting stop distances:

$$\text{fees\_per\_share} = \text{CalculateRoundTripFees}(P_{\text{entry}}, P_{\text{entry}})$$

$$\text{Required\_SL\%} = \frac{\text{fees\_per\_share}}{\text{MAX\_COST\_R} \times P_{\text{entry}}}$$

$$\text{Max\_Allowed\_SL\%} = \text{FEE\_VIABILITY\_K} \times \left(\frac{\text{ATR}_{14}}{P_{\text{entry}}}\right)$$

$$\text{Viable} \iff \text{Required\_SL\%} \le \text{Max\_Allowed\_SL\%}$$

Where:
- $\text{MAX\_COST\_R} = 0.25$ (Maximum 25% of 1R risk consumed by transaction costs)
- $\text{FEE\_VIABILITY\_K} = 1.0$ (Configurable tolerance multiplier)

If $\text{Viable} = \text{False}$, the symbol is dropped before running any strategy models with reason `"fee_unviable"`.

### 2.2 Post-Fill SL/TP Re-Anchoring (Phase B1/B3)

Given:
- Proposed entry: $P_{\text{entry}}$
- Proposed stop loss: $\text{SL}_{\text{prop}}$
- Proposed take profit: $\text{TP}_{\text{prop}}$
- Fill price after slippage: $P_{\text{fill}} = \text{round}(P_{\text{entry}} \times (1 \pm \text{slip}), 2)$

Distances are preserved:
$$\Delta_{\text{SL}} = |P_{\text{entry}} - \text{SL}_{\text{prop}}|$$
$$\Delta_{\text{TP}} = |\text{TP}_{\text{prop}} - P_{\text{entry}}|$$

Re-anchored levels assigned to position ledger:
$$\text{SL}_{\text{anchored}} = P_{\text{fill}} - \Delta_{\text{SL}} \quad (\text{BUY})$$
$$\text{TP}_{\text{anchored}} = P_{\text{fill}} + \Delta_{\text{TP}} \quad (\text{BUY})$$

$$\text{Effective } R:R = \frac{|\text{TP}_{\text{anchored}} - P_{\text{fill}}|}{|\text{SL}_{\text{anchored}} - P_{\text{fill}}|} = \frac{\Delta_{\text{TP}}}{\Delta_{\text{SL}}} \equiv R:R_{\text{planned}}$$

---

## 3. Configuration Inventory (Read-Only Additions)

As per system instructions, zero existing values in `config.py` or `.env` were altered. The following new read-only constants were registered in `macros/config.py`:

| Constant Name | Type | Value | Scope | Description |
| :--- | :--- | :--- | :--- | :--- |
| `TIMEFRAME_MODE` | `str` | `"fixed"` | Global | Signal evaluation mode (`"fixed"`, `"fixed_15m"`, or `"auto"`) |
| `TIMEFRAME_DEFAULT` | `str` | `"5m"` | Global | Primary signal bar interval (`"5m"` or `"15m"`) |
| `ALLOWED_TIMEFRAMES` | `tuple` | `("5m", "15m")` | Validation | Valid resampled intervals |
| `SANITY_MAX_DEVIATION_PCT` | `float` | `3.0` | Risk Guard | Max price jump allowed vs last close before halt |
| `REACH_QUANTILE` | `float` | `0.80` | Sizing | MFE reachability cap quantile |
| `FEE_VIABILITY_K` | `float` | `1.0` | Screener | Tolerance multiplier for fee-viability pre-screen |
| `TF_MIN_DAYS` | `int` | `15` | Learner | Minimum days before auto-timeframe switch evaluation |
| `TF_MIN_TRADES` | `int` | `30` | Learner | Minimum sample trades before timeframe re-selection |
| `TF_SWITCH_MARGIN_R` | `float` | `0.15` | Learner | Minimum performance delta in R units required to switch |
| `TF_COOLDOWN_DAYS` | `int` | `5` | Learner | Lockout period between consecutive timeframe switches |
| `ACTIVE_QUOTE_MAX_AGE_SEC` | `int` | `60` | Position Mgr | Maximum age in seconds for active position monitoring ticks |

---

## 4. Test Verification Suite Evidence

All phases have dedicated, automated test suites executed under Python 3.12:

```text
======================= 27 passed in 29.20s ========================
macros/tests/test_phase_a_data_integrity.py (7 passed):
  - test_synthetic_candles_blocked_in_paper_mode               [PASSED]
  - test_failed_fetch_triggers_freeze_and_alert                [PASSED]
  - test_resampling_boundary_alignment                         [PASSED]
  - test_upstox_instrument_master_isin_resolution             [PASSED]
  - test_paper_broker_does_not_write_market_prices             [PASSED]
  - test_price_sanity_guard_triggers_on_jump                   [PASSED]
  - test_conservative_intrabar_evaluation_order               [PASSED]

macros/tests/test_phase_b_execution_risk.py (12 passed):
  - TestFeeFloorWideningRemoved::test_rr_at_least_2_low_vol    [PASSED]
  - TestFeeFloorWideningRemoved::test_rr_at_least_2_med_vol    [PASSED]
  - TestFeeFloorWideningRemoved::test_rr_at_least_2_sail_like  [PASSED]
  - TestFeeFloorWideningRemoved::test_fee_floor_absent         [PASSED]
  - TestSlippageAndReanchoring::test_worst_case_sizing_hal     [PASSED]
  - TestSlippageAndReanchoring::test_reanchoring_preserves_rr  [PASSED]
  - TestSlippageAndReanchoring::test_broker_stores_reanchored  [PASSED]
  - TestEdgeBelowCostRejection::test_blocks_tiny_edge          [PASSED]
  - TestEdgeBelowCostRejection::test_good_proposal_passes      [PASSED]
  - TestLearnedParameterInjection::test_no_hardcoded_mults     [PASSED]
  - TestPostFillRiskCap::test_risk_within_cap_hal              [PASSED]
  - TestPostFillRiskCap::test_risk_within_cap_sail             [PASSED]

macros/tests/test_phase_c_timeframe.py (8 passed):
  - TestPhaseC1ConfigConstants::test_timeframe_constants_exist [PASSED]
  - TestPhaseC1ConfigConstants::test_risk_and_sanity_constants [PASSED]
  - TestPhaseC2TimeframeResampling::test_15m_resampling_align  [PASSED]
  - TestPhaseC3FeeViabilityPreScreen::test_unviable_rejected   [PASSED]
  - TestPhaseC3FeeViabilityPreScreen::test_viable_accepted     [PASSED]
  - TestPhaseC5OptimizerBoundsLockdown::test_locked_bounds     [PASSED]
  - TestPhaseC5OptimizerBoundsLockdown::test_enforces_rr_ge_2  [PASSED]
  - TestPhaseC5OptimizerBoundsLockdown::test_grid_pairs_rr     [PASSED]
```

