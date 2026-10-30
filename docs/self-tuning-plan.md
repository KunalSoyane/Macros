# 🧠 Continuous Self-Tuning & Memory Architecture — Revised Plan

> **Scope**: Paper trading only (`MACROS_ENV=paper`). No write path to `config.py` or `.env`.
> **Write Authorization**: The learner writes exclusively to PostgreSQL tables (`params_versions`, `learner_runs`, `learner_history`, `learner_parameters`, `predictions`).
> **Read-Only Constraints**: Hard caps, `PARAM_BOUNDS`, and `PARAM_CONSTRAINTS` in `config.py` are strictly read-only at runtime. The LLM produces no applied numeric parameters.
> **Repository Ground Truth (Verified)**:
> - `config.py`: Hard caps (`START_CAPITAL_INR=10000.0`, `DAILY_LOSS_LIMIT_INR=1000.0`, `EQUITY_FLOOR_INR=8000.0`, `MAX_LEVERAGE=5.0`, `MAX_RISK_PER_TRADE_PCT=2.0`, `MAX_OPEN_POSITIONS=3`, `SECTOR_RISK_BUDGET_PCT=3.0`, `PROPOSALS_PER_CYCLE=5`, `SELECTED_PER_CYCLE=2`, `PARAM_BOUNDS` stub).
> - `docs/` and `brain/security/` exist in repository root (verified).
> - `core/strategies/base.py`: `BaseStrategy.generate(symbol, snapshot, regime)` is a pure function.
> - `core/analysis/indicators.py`: `TechnicalSnapshot` currently lacks ADX, Keltner, gap%, volume ratio, sector returns, daily bars.
> - `exec/fees.py`: Upstox intraday fee calculation matches ₹13.62 per ₹5,000 leg round trip.
> - `risk_guard/compliance.py` & `risk_guard/caps.py`: Compliance checks for CNC delivery short-selling and leverage bounds.

---

## 1. Direct Answer: Memory Across Rebuilds

| Component | Persistence & Behavior |
|---|---|
| **PostgreSQL `postgres_data` volume** | **Persists** across `docker compose build`, `docker compose down`, and container restarts. Only destroyed by explicit `docker compose down -v`. |
| **Learner Tables (`learner_parameters`, `learner_history`)** | **Persists** in PostgreSQL. However, current engine startup lacks parameter hydration into strategy execution instances. |
| **Strategy Instance Defaults (`atr_sl_mult`, `rr_ratio`)** | **Currently static in code**. This plan creates the runtime hydration bridge from `params_versions` to `run_cycle()`. |
| **`params_versions`, `learner_runs`, `ShadowResolver`** | **New components**. They provide complete parameter auditability, idempotent overnight optimization, and realistic counterfactual replay. |

---

## 2. Revised Architecture Diagram

```mermaid
flowchart TD
    subgraph Startup ["Container Startup & Hydration"]
        S1[Query latest active version from params_versions] --> S2{Query Result?}
        S2 -- "Empty Table (Fresh DB)" --> S3["Seed Version 1 from config defaults\nLog INFO + Discord Alert\nContinue Startup"]
        S2 -- "DB Error / Corrupt Snapshot" --> S4["🚨 Raise Fatal RuntimeError\nEngage RiskGuard Freeze\nRefuse to Trade"]
        S2 -- "Active Snapshot Found" --> S5[Hydrate in-memory params cache\nFreeze snapshot for cycle]
    end

    subgraph LiveCycle ["Live Trading Cycle (every CYCLE_SECONDS = 300s)"]
        S5 --> A[Read frozen params snapshot]
        A --> B["Strategies emit up to PROPOSALS_PER_CYCLE (5) proposals"]
        B --> C["Log ALL 5 proposals to predictions\n(params_version, regime, cost_R, p*, executed=bool)"]
        C --> D["Cost Gate & Risk Guard vetting\n(cost_R <= 0.25, E > 0, RR >= 2.0)"]
        D --> E["PaperBroker executes <= SELECTED_PER_CYCLE (2)"]
        E --> F["PositionManager (30s sniper)\ntracks SL / TP / trailing / cutoffs"]
        F --> G["Position Close Event:\nCompute net R-multiple after fees\nResolve prediction (EXECUTED)"]
        G --> H["Bandit Weight Update:\nReward = Net R-multiple after fees"]
    end

    subgraph ShadowEngine ["ShadowResolver (Async Background Worker)"]
        C -- "Non-executed proposals" --> SR1["Queue non-selected & shadow candidates"]
        SR1 --> SR2["Replay subsequent 5m candles\nEntry at next Open + slippage\nSL-first intra-candle rule"]
        SR2 --> SR3["Deduct exact fees.py + slippage\nWeight by SHADOW_WEIGHT (0.5)\nResolve prediction (SHADOW)"]
    end

    subgraph IdleValidation ["Idle Validation Gate (Daily, IST 16:00–05:00)"]
        I1["Acquire advisory DB lock in learner_runs"] --> I2{"Check cooldown & data:\nDays since change >= LEARNER_COOLDOWN_DAYS (5)?\nMin trades per fold met?"}
        I2 -- No --> I3["Log outcome (skipped_lock / insufficient_data)\nRelease lock, no change"]
        I2 -- Yes --> I4["Propose ONE parameter candidate:\n(atr_sl_mult OR rr_ratio)\nEnforce PARAM_BOUNDS & drift <= 30%"]
        I4 --> I5["Day-Level Block Bootstrap Backtest\n(Resample trading days on OOS data)"]
        I5 --> I6{"Bootstrap lower bound beats\ncurrent baseline by margin?"}
        I6 -- Yes --> I7["Write to params_versions (Version N+1)\nRecord learner_history & learner_runs\nDiscord Notification"]
        I6 -- No --> I8["Log outcome = margin_not_met\nRelease lock, no change"]
    end

    subgraph AutoRollback ["Auto-Rollback Monitor (Continuous)"]
        G --> R1["Track rolling expectancy over ROLLBACK_WINDOW_TRADES (40)"]
        R1 --> R2{"(rolling_mean_R - baseline_R) < -ROLLBACK_ABS_TOLERANCE_R (-0.35R)\nAND lower confidence bound < 0?"}
        R2 -- Yes --> R3["Revert to rollback_pointer\nWrite rollback row to params_versions\nTrigger LEARNER_COOLDOWN_DAYS cool-off\nDiscord Alarm"]
        R2 -- No --> R4[Continue normal operation]
    end

    subgraph LLMReviewer ["LLM Narrative Reviewer (Weekly / Async)"]
        L1["Export sanitized aggregate stats\n(zero keys, zero balances, zero credentials)"] --> L2["Gemini -> Groq -> OpenRouter chain\n(FreeLLM disabled by default)"]
        L2 --> L3["JSON Schema Validation\n(param must match PARAM_BOUNDS enum)"]
        L3 --> L4["Sanitize rationale (escape HTML, max 255 chars)\nQueue hypothesis for Idle Gate\n(Never directly applies parameters)"]
    end

    I7 --> S5
    R3 --> S5
```

---

## 3. The Seven Pillars

### Pillar 1 — Pooled Statistical Learning & Empirical-Bayes Shrinkage

**Problem**: At ~2 executed trades/day across 30+ symbols, an individual `(symbol, strategy)` pair generates only 10–15 trades a month. Estimating win rates, Brier scores, or bandit parameters on 5–10 samples is statistically indistinguishable from white noise.

**Solution — Hierarchical Pooling**:
1. **Pooling Dimensions**: Parameters are learned pooled across:
   $$\text{Cell} = (\text{strategy}, \text{regime\_label}, \text{vol\_bucket})$$
   where `vol_bucket` is derived from `atr_pct` at trade entry:
   - `LOW_VOL`: $\text{atr\_pct} < 0.5\%$
   - `NORMAL_VOL`: $0.5\% \le \text{atr\_pct} \le 1.5\%$
   - `HIGH_VOL`: $\text{atr\_pct} > 1.5\%$
2. **Empirical-Bayes Shrinkage**:
   For any symbol $s$, effective parameter $\theta_s$ shrinks toward the pooled mean $\theta_{\text{pool}}$:
   $$\theta_s = w_s \cdot \hat{\theta}_s + (1 - w_s) \cdot \theta_{\text{pool}}$$
   where shrinkage weight $w_s = \max\left(0.0, \frac{N_s - N_{\text{min}}}{N_s}\right)$ with $N_{\text{min}} = \text{LEARN\_MIN\_TRADES} = 30$.
   Until a specific symbol accumulates 30 real executed trades, $w_s = 0$ and the system relies 100% on the robust pooled estimate.
3. **ATR Multiples Scale Dynamically**: Because entry/stop/target distances are parameterized as multiples of ATR ($1.0 \times \text{ATR}$, $1.5 \times \text{ATR}$), volatility differences across stocks (e.g. TCS moving 0.7%/day vs IDEA moving 3%/day) are normalized automatically into unit risk ($1R$).

---

### Pillar 2 — Log Everything + Realistic ShadowResolver

1. **Full Funnel Logging**:
   Every 5-minute cycle, `PROPOSALS_PER_CYCLE = 5` proposals are generated and recorded into the `predictions` table:
   - `cycle_id`, `symbol`, `strategy_name`, `params_version` (FK)
   - `entry_price`, `sl`, `tp`, `confidence`, `regime_label`, `sector`
   - `cost_R`, `breakeven_p`, `executed` (bool), `reject_reason`
2. **Signal Volume Multiplier**:
   - Total generated proposals: 5 per cycle
   - Executed trades: at most 2 per cycle
   - Signal multiplier: $\frac{5 \text{ proposals}}{2 \text{ executed}} = 2.5\times$ observation rate (not 3x or 5x).
3. **ShadowResolver Realistic Execution**:
   - **Entry Execution**: Simulated fill occurs at the **Open of the candle following the signal candle** plus slippage model ($0.05\%$), never at the close of the signal candle.
   - **Intra-Candle Conflict Resolution (SL-First Rule)**: If both SL and TP price levels fall within the [Low, High] range of the same 5-minute candle, the simulator assumes **SL was hit first**. This prevents optimistic backtest bias.
   - **Fault Exclusion**: Proposals rejected due to system or infrastructure faults (`stale_data`, `api_error`, `risk_freeze`) are tagged `is_fault = True` and excluded from training datasets.
   - **Weighting**: Shadow observations carry `is_shadow = True` and are weighted by $\text{SHADOW\_WEIGHT} = 0.5$ (stated as assumption) relative to real executed fills.

---

### Pillar 3 — Parameterization, Constraints & Deadlock Prevention

1. **Reparameterization as $(atr\_sl\_mult, rr\_ratio)$**:
   Rather than tuning SL and TP independently (which risks proposing $RR < 2.0$), the tunable pair is defined as:
   $$\text{Tunables} = (\text{atr\_sl\_mult}, \text{rr\_ratio}), \quad \text{where } \text{atr\_tp\_mult} = \text{atr\_sl\_mult} \times \text{rr\_ratio}$$
   - Bound: $\text{rr\_ratio} \ge 2.0$ enforced globally.
   - Rule: "One change per run" permits modifying `atr_sl_mult` OR `rr_ratio`, never both in the same idle run.
   - **Deadlock Proof**:
     - When adjusting `atr_sl_mult` within $[1.0, 1.5]$, `rr_ratio` remains $\ge 2.0$, ensuring target multiple scales proportionally and $RR \ge 2.0$ holds identically.
     - When adjusting `rr_ratio` within $[2.0, 4.0]$, $\text{rr\_ratio} \ge 2.0$ is maintained by boundary clamping.
     - Therefore, every single reachable configuration mathematically satisfies $RR \ge 2.0$.
2. **Tri-Level Enforcement of $RR \ge 2.0$**:
   - **Optimizer**: Candidate generator enforces `rr_ratio >= 2.0`.
   - **Risk-Guard**: Compliance gate rejects any proposal where $\frac{|tp - entry|}{|entry - sl|} < 2.0$.
   - **Automated Tests**: Unit test suites assert no proposal with $RR < 2.0$ can be signed or emitted.
3. **Grid Arithmetic & Selection**:
   - Discrete grid for validation:
     - For $\text{SL} = 1.0 \implies \text{TP} \in \{2.0, 2.5, 3.0, 3.5, 4.0\} \implies 5 \text{ pairs}$
     - For $\text{SL} = 1.3 \implies \text{TP} \in \{2.6, 3.0, 3.5, 4.0\} \implies 4 \text{ pairs}$ (since $2.6/1.3 = 2.0, 3.0/1.3 = 2.31$)
     - For $\text{SL} = 1.5 \implies \text{TP} \in \{3.0, 3.5, 4.0\} \implies 3 \text{ pairs}$ (since $3.0/1.5 = 2.0, 3.5/1.5 = 2.33$)
     - **Total Grid Size** $= 5 + 4 + 3 = 12 \text{ pairs}$ (corrected from 14).
   - *Status of $\text{SL} = 1.8$*: With maximum $\text{TP} = 4.0$, $\frac{4.0}{1.8} = 2.22 \ge 2.0$, which is mathematically valid. However, $\text{SL} = 1.8$ is **excluded as an intentional design choice** to keep the intraday search space compact and focused on tighter capital preservation, not due to an RR impossibility.
4. **Cooldown & Cycle Math**:
   - NSE intraday session: 09:15 to 15:30 IST $= 375 \text{ minutes}$.
   - 5-minute cycles per day: $\frac{375 \text{ min}}{5 \text{ min}} = 75 \text{ cycles} = 1 \text{ trading day}$.
   - 5 trading days $= 5 \times 75 = 375 \text{ cycles}$ (corrected from "75 cycles = 5 days").
   - Config setting: `LEARNER_COOLDOWN_DAYS = 5`.
   - *Interaction with once-a-day idle run*: The idle worker runs once nightly. A cooldown of 5 trading days ensures that after parameter $\theta$ is changed on day $T$, the learner will not consider modifying $\theta$ again until at least day $T + 5$, giving the live paper system 5 full market sessions to generate out-of-sample evaluations.

---

### Pillar 4 — Statistical Rigor & Auto-Rollback

1. **Noise Analysis & Rollback Threshold**:
   - *Failure of percentage-based rollback*: Rule $(E < E_{\text{baseline}} \times 0.90)$ fails when baseline expectancy is negative (multiplying a negative number by $0.90$ increases the threshold) and triggers false alarms on normal sample variance.
   - *Noise Derivation*:
     - Assume per-trade standard deviation $\sigma \approx 1.0R$.
     - Over $N = 20$ trades: Standard Error $SE = \frac{1.0}{\sqrt{20}} \approx 0.2236R$.
     - With a threshold of $0.10R$: $Z = \frac{-0.10}{0.2236} = -0.447 \implies \Phi(-0.447) \approx 32.7\%$ false rollback rate per check!
   - *Hardened Specification*:
     - Window size: $\text{ROLLBACK\_WINDOW\_TRADES} = 40$.
     - At $N = 40$: $SE = \frac{1.0}{\sqrt{40}} \approx 0.1581R$.
     - Tolerance: $\text{ROLLBACK\_ABS\_TOLERANCE\_R} = 0.35R$.
     - Test statistic: $Z = \frac{-0.35}{0.1581} = -2.213 \implies \Phi(-2.213) \approx 1.34\%$ false rollback rate.
     - **Dual Gate**: Rollback triggers IF AND ONLY IF:
       $$(\overline{R}_{\text{rolling}} - \overline{R}_{\text{baseline}}) < -\text{ROLLBACK\_ABS\_TOLERANCE\_R} \quad \text{AND} \quad \text{LCB}_{95\%}(\Delta R) < 0$$
2. **Rollback Cool-Off**:
   When a rollback occurs, the reverted parameter enters an immediate cool-off period of `LEARNER_COOLDOWN_DAYS = 5`, preventing cyclical re-triggering.
3. **Day-Level Block Bootstrap**:
   Candles and signals within the same trading session (and across same-sector symbols) exhibit high cross-correlation. Standard i.i.d. bootstrap artificially shrinks confidence intervals. The validation engine resamples **entire trading days with replacement**, preserving intraday and sector dependencies.
4. **Expected Time to First Parameter Change**:
   With $\sim 2$ executed trades/day and requirement of $N \ge 40$ trades per regime fold, accumulating sufficient statistical mass requires approximately 20–25 trading days ($\sim 1 \text{ calendar month}$). The idle validation runner will log `outcome = insufficient_data` throughout the first month. **Early silence is mathematically expected and correct.**
5. **Invariance Look-Ahead Test**:
   To guarantee zero look-ahead bias in plugins, an invariance test runs: for historical bar $t$, replace all bars from $t+1$ to $T$ with random Gaussian noise. The proposal emitted at bar $t$ must be strictly identical to the original output.

---

### Pillar 5 — Immutable Versioning & Run Auditing

1. **`params_versions` Table (Master Ledger)**:
   ```sql
   CREATE TABLE params_versions (
       version INT PRIMARY KEY,
       snapshot JSONB NOT NULL,
       source VARCHAR(32) NOT NULL, -- 'baseline' | 'change' | 'rollback'
       created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
   );
   ```
   - Holds the complete frozen parameter dictionary across all strategies and regimes.
   - Version 1 is seeded automatically at startup from `config.py` defaults if the table is empty.
2. **`learner_runs` Table (Idempotent Execution Audit)**:
   ```sql
   CREATE TABLE learner_runs (
       id BIGSERIAL PRIMARY KEY,
       started_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
       completed_at TIMESTAMP WITH TIME ZONE,
       outcome VARCHAR(32) NOT NULL, -- 'changed' | 'margin_not_met' | 'insufficient_data' | 'error' | 'skipped_lock'
       candidate_param VARCHAR(64),
       candidate_value FLOAT,
       stats JSONB
   );
   ```
   - Logs every single overnight invocation.
   - Idempotency is enforced by querying `learner_runs` for successful runs in the current trading date window, NOT by checking `param_changes`.
3. **`param_changes` / `learner_history` Table**:
   - Records discrete adjustments with Foreign Keys pointing to `params_versions(version)`: `before_version` and `after_version`.
   - Stores `rollback_pointer` referencing the prior stable change row.

---

### Pillar 6 — Fail-Safe Startup & Container Health

1. **Startup Distinctions**:
   - **Empty Learner Tables (Fresh Database)**: Seed `params_versions` version 1 from `config.py` defaults, record initial snapshot, dispatch a Discord notification, and proceed with normal startup.
   - **Database Connection Error or Corrupt JSON Snapshot**: **Fail loudly**. Raise a fatal `RuntimeError`, log the exact failure, and do NOT fall back to hardcoded defaults silently.
2. **Docker Healthcheck Semantics**:
   - Docker container healthchecks (`HEALTHCHECK`) provide status visibility to `docker ps` and monitoring dashboards; they **do not terminate or pause** a running container process.
   - **Application-Level Enforcement**: If parameters cannot be hydrated at container startup, the trading engine itself aborts execution by raising an exception, or immediately sets `is_frozen = True` in RiskGuard, refusing to evaluate signals or place orders.

---

### Pillar 7 — Governed LLM Narrative Reviewer

1. **Provider Priority & Security**:
   - Provider chain: `GeminiProvider` (primary) $\to$ `GroqProvider` (fallback 1) $\to$ `OpenRouterProvider` (fallback 2).
   - `FREELLM_BASE_URL`: Plain HTTP, unverified external service. **Disabled by default** until the user confirms its host security and logging policy.
2. **Strict Schema Bounding**:
   - Output must parse through Pydantic model `LLMResearchOutput`.
   - `hypothesis_tests[].param` must strictly match an Enum of allowed parameter keys defined in `Settings.PARAM_BOUNDS`.
3. **Untrusted Text Handling**:
   - The LLM's `rationale` field is treated as untrusted text.
   - Truncated to 255 characters, stripped of markdown/HTML injection characters on dashboard render, and **strictly excluded** from subsequent prompt injection contexts.

---

## 4. Trade Volume & Fee Mechanics

### Mathematical Discrepancy & Open Constraint
- *Cycle Frequency*: A 5-minute cycle runs 75 times per NSE day ($375 / 5 = 75$).
- *Hypothetical Maximum Entries*: If 2 proposals were selected every cycle, the engine would execute:
  $$2 \times 75 = 150 \text{ trades/day}$$
- *Fee Impact*: At ₹13.62 round-trip fee on a ₹5,000 order leg (verified in `exec/fees.py`), 150 trades would incur:
  $$150 \times ₹13.62 = ₹2,043.00 \text{ in mandatory brokerage and taxes}$$
- *Capital Ruin Risk*: For an account with `START_CAPITAL_INR = 10,000` and `DAILY_LOSS_LIMIT_INR = 1,000` (or stated ₹100), just 7 to 73 trades of transaction costs alone would trip the daily freeze without a single market loss!
- **Mandatory Configuration Additions**:
  - `MAX_TRADES_PER_DAY`: Integer cap in `config.py` (marked `Field(default=6, description="Max allowed trade executions per day")`).
  - `MAX_COST_R = 0.25`: Limits round-trip cost to at most 25% of initial risk $1R$.
  - **Open Question**: Confirm whether "2 selected" was intended as a cycle concurrency ceiling or a daily total budget.

---

## 5. Seven-Step Implementation Roadmap

| Step | Milestone & Goal | Files / Modules | DB Migrations & Schema Order | Automated Tests | Gate & Acceptance Criteria |
|---|---|---|---|---|---|
| **Step 1** | **Persistence & Master Versioning** | `core/data/models.py`, `core/learner/service.py`, `config.py` | 1. Create `params_versions`<br>2. Create `learner_runs`<br>3. Add `params_version` FK to `predictions`, `trades`, `learner_history` | `test_fresh_db_seed()`, `test_db_error_fails()`, `test_schema_integrity()` | Clean startup hydrates V1 on fresh DB; raises on corrupt DB; zero silent fallback. |
| **Step 2** | **Full Funnel Logging & Shadow Engine** | `core/strategies/runner.py`, `core/learner/shadow_resolver.py`, `exec/fees.py` | Add `cost_R`, `breakeven_p`, `is_shadow` columns to `predictions` | `test_shadow_resolver_realism()`, `test_sl_first_conflict()`, `test_fault_exclusion()` | All 5 proposals logged per cycle; shadow trades enter at next Open + slippage; SL-first rule verified. |
| **Step 3** | **Cost Gate & Sizing Calibration** | `core/strategies/allocator.py`, `core/strategies/sizing.py`, `exec/fees.py` | Read-only config updates: `MAX_COST_R`, `MAX_TRADES_PER_DAY` | `test_cost_gate_boundary()`, `test_kelly_wilson_sizing()`, `test_edge_below_cost()` | Vetoes proposals where $\text{cost\_R} > 0.25$ or expected edge $E \le 0$; delivery fee correctly incorporates ₹20 DP charge. |
| **Step 4** | **Discrete Grid & Constraint Optimizer** | `core/learner/optimizer.py`, `config.py` | None (reads `params_versions`) | `test_rr_pairwise_constraint()`, `test_grid_size_twelve()`, `test_one_change_per_run()` | Candidate generation bounded to 12-pair grid; guarantees $RR \ge 2.0$; single parameter change per run. |
| **Step 5** | **Idle Backtester & Block Bootstrap** | `core/backtest/engine.py`, `core/learner/service.py` | Insert audit records into `learner_runs` | `test_day_block_bootstrap()`, `test_invariance_lookahead()`, `test_cooldown_five_days()` | Idle run resamples whole trading days; zero look-ahead bias under future noise injection; respects 5-day cooldown. |
| **Step 6** | **Dual-Gate Auto-Rollback** | `core/learner/rollback.py`, `core/alerts/discord.py` | Record rollback event in `params_versions` and `learner_history` | `test_rollback_noise_immunity()`, `test_rollback_on_negative_baseline()`, `test_rollback_cooloff()` | False rollback probability $\le 1.5\%$ on $N=40$; negative baseline degradation handled correctly; cool-off engaged. |
| **Step 7** | **LLM Narrative Reviewer & Dashboard** | `core/research/reviewer.py`, `dashboard/app.py`, `dashboard/templates/` | None (reads `params_versions` and `learner_runs`) | `test_llm_schema_bounding()`, `test_rationale_sanitization()`, `test_freellm_disabled_default()` | LLM parameters strictly constrained to enum; rationale sanitized; FreeLLM disabled by default. |

---

## 6. Config Additions (`config.py`)

The following constants are added to `Settings` (read-only at runtime):
```python
    # ── Self-Tuning & Learner Controls ───────────────────────────────────────
    ROLLBACK_WINDOW_TRADES: int = Field(
        default=40, description="Rolling window size in trades for statistical rollback evaluation."
    )
    ROLLBACK_ABS_TOLERANCE_R: float = Field(
        default=0.35, description="Absolute R-multiple degradation threshold triggering rollback."
    )
    PARAM_DRIFT_CAP_PCT: float = Field(
        default=0.30, description="Maximum cumulative parameter drift allowed from baseline Version 1 (30%)."
    )
    LEARNER_COOLDOWN_DAYS: int = Field(
        default=5, description="Minimum trading days required between successive adjustments to the same parameter."
    )
    MAX_TRADES_PER_DAY: int = Field(
        default=6, description="Hard cap on maximum live/paper trade executions per calendar day (TODO: confirm)."
    )
    MAX_COST_R: float = Field(
        default=0.25, description="Maximum allowable round-trip transaction cost as a fraction of initial risk 1R."
    )
    SHADOW_WEIGHT: float = float(
        Field(default=0.5, description="Weight multiplier applied to shadow trades relative to real executions.")
    )

    # ── Pairwise Constraints (Read-Only) ─────────────────────────────────────
    PARAM_CONSTRAINTS: dict[str, Any] = Field(
        default_factory=lambda: {
            "min_rr_ratio": 2.0,
            "max_rr_ratio": 4.0,
            "allowed_sl_multipliers": (1.0, 1.3, 1.5),
        },
        description="Pairwise relational boundaries enforced across tuning parameters.",
    )
```

---

## 7. Checklist Table (Items 1–22)

| Item | Requirement Summary | Addressed Section |
|---|---|---|
| **1** | Grid size corrected to 12 pairs (5 + 4 + 3) | Section 3 (Pillar 3.3) |
| **2** | $\text{SL} = 1.8$ valid with TP 4.0 ($RR=2.22$), excluded by design choice | Section 3 (Pillar 3.3) |
| **3** | Cooldown: 375 min / 5 min = 75 cycles = 1 day; 5 days = 375 cycles | Section 3 (Pillar 3.4) |
| **4** | Shadow data multiplier: 5 proposals / 2 executed = 2.5x | Section 3 (Pillar 2.2) |
| **5** | Reparameterize as $(atr\_sl\_mult, rr\_ratio)$, one change per run | Section 3 (Pillar 3.1) |
| **6** | Tri-level enforcement of $RR \ge 2.0$ & `PARAM_CONSTRAINTS` in `config.py` | Section 3 (Pillar 3.2), Section 6 |
| **7** | Hardened rollback math: $\Delta R < -0.35R$ on $N=40$, noise derivation | Section 3 (Pillar 4.1) |
| **8** | Rollback cool-off period prevents immediate re-triggering | Section 3 (Pillar 4.2) |
| **9** | `params_versions` master table with full JSONB snapshot | Section 3 (Pillar 5.1) |
| **10** | `learner_runs` table logging all idle runs for idempotency | Section 3 (Pillar 5.2) |
| **11** | Startup: fresh DB seeds V1; DB error / corrupt snapshot fails loudly | Section 3 (Pillar 6.1) |
| **12** | Docker healthcheck does not stop container; engine enforces internal gate | Section 3 (Pillar 6.2) |
| **13** | Day-level block bootstrap replaces i.i.d. bootstrap | Section 3 (Pillar 4.3) |
| **14** | Shadow realism: next Open + slippage, SL-first conflict rule, fault exclusion | Section 3 (Pillar 2.3) |
| **15** | Expected time to first change: ~1 month required for statistical mass | Section 3 (Pillar 4.4) |
| **16** | Invariance look-ahead test (future noise replacement) | Section 3 (Pillar 4.5) |
| **17** | LLM provider order: Gemini $\to$ Groq $\to$ OpenRouter; FreeLLM disabled | Section 3 (Pillar 7.1) |
| **18** | LLM output parameter enum validation & rationale sanitization | Section 3 (Pillar 7.2, 7.3) |
| **19** | Trade volume & fee mechanics: 150 trades/day would wipe account in fees | Section 4 |
| **20** | Added all required learner constants to `config.py` specification | Section 6 |
| **21** | Verified `docs/` and `brain/security/` exist in repository | Header note, Section 1 |
| **22** | Comprehensive gate table with all required statistical & security tests | Section 5 (Roadmap) |

---

## 8. Open Questions

1. **Trade Selection Cadence & Daily Budget**:
   - `PROPOSALS_PER_CYCLE = 5` and `SELECTED_PER_CYCLE = 2` yields up to 150 entries/day.
   - At ₹13.62 round-trip fees on a ₹5,000 order, 150 trades cost ₹2,043/day in fees alone.
   - *Question for Owner*: Confirm if `SELECTED_PER_CYCLE = 2` is a concurrency ceiling per 5-minute slice, and confirm the target `MAX_TRADES_PER_DAY` (recommended: 4 to 6 trades/day).
2. **Strategy Mean Reversion Target vs Global RR**:
   - The strategy spec for `mean_reversion` allows $TP \ge 1.5R$, whereas the global platform rule enforces $RR \ge 2.0$.
   - *Question for Owner*: Should `mean_reversion` be strictly required to seek $RR \ge 2.0$ (matching the global gate), or should `mean_reversion` be granted a documented exemption to emit $1.5R$ in range regimes?
3. **FreeLLM Provider & Privacy**:
   - `FREELLM_BASE_URL=http://127.0.0.1:3001/v1` connects to a local/unverified proxy over plain HTTP.
   - *Question for Owner*: What model/service operates at port 3001, and is it authorized to receive sanitized trade proposal metadata?
