# Agent Durable Memory

## 0. Current Session Summary (2026-11-06 — Kronos Active Prediction Engine Integration)

### Kronos Integration Context
- **Objective**: Wire Kronos (`NeoQuasar/Kronos-mini` transformer) into `macros-core` as an active directional prediction signal in paper mode.
- **Completed Components**:
  - `macros/config.py`: Added `KRONOS_SCORE_INFLUENCE_CAP = 0.15` (independent of `LLM_SCORE_INFLUENCE_CAP = 0.20`, read-only to learner).
  - `macros/core/research/enricher.py`: Extended `EnrichedProposal` with `kronos_direction`, `kronos_confidence`, and `kronos_delta`. Added `apply_kronos_signal()` free function that preserves Security Gate 1 invariants (trade params immutable), aligns direction (+cap on agreement, -cap on opposition, 0 on HOLD), and clamps adjusted confidence to [0, 1].
  - `macros/core/engine.py`: Instantiated `KronosClient` in `TradingEngine.__init__`. Fetches per-symbol prediction during `run_cycle()` stored in `kronos_signals` dict. Step 4b applies signal post-LLM enrichment before allocator ranking.
  - `macros/core/strategies/allocator.py`: `persist_enrichments()` writes `kronos_signal` JSONB blob to PostgreSQL.
  - `macros/core/data/db.py`: Added idempotent migration `ALTER TABLE proposal_enrichments ADD COLUMN IF NOT EXISTS kronos_signal JSONB`.
  - `macros/tests/test_kronos_engine_integration.py`: 18 tests (K1–K12) covering disabled client, exception tolerance, arithmetic clamping, direction alignment, invariant protection, engine wiring, and end-to-end smoke. All 18 pass; 100/100 regression suite passes.

---

## 0-PREV-2. Previous Session Summary (2026-11-05 — Data Persistence, Session Finalizer & Learner Semantics)

### Data Persistence & Finalizer Context
- **Objective**: Raw 1-minute candle persistence, session finalizer marker, backfill validation, and learner retry/superseded semantics.
- **Completed Components**:
  - `macros/core/engine.py`: Persist raw completed 1m candles directly to PostgreSQL (`_persist_completed_1m_candles`), filtered by per-symbol in-memory high-water marks initialized from `SELECT max(ts)`. Lazy instrument resolution and daily-refreshed in-memory cache (`Instrument` table).
  - `macros/core/data/session_finalizer.py`: Scheduled at ~15:32 IST in data service. Fetches full day 1m bars, validates timestamps, OHLC sanity, no gaps, volume, dedup, persists to DB, and inserts `session_finalized(date, symbols_ok, symbols_failed)`.
  - `macros/core/learner/scheduler.py`: Decoupled `PostMarketScheduler` from Redis market data; waits exclusively on the `session_finalized` DB row.
  - `macros/core/learner/orchestrator.py`: Idle sweep queries per-symbol and per-interval with minimum bars requirement; advisory-only.
  - `macros/core/data/models.py` & DB: Learner attempt/superseded semantics in `learner_runs` (`run_date`, `attempt`, `is_superseded`). Weekday runs with 0 candles record `error_missing_data` and alert, never `skipped_no_session`.
  - `macros/scripts/backfill_candles.py`: Idempotent backfill script for historical candles.

---

## 0-PREV-1. Previous Session Summary (2026-11-04 — Fee-Viability Remodeling & Crypto Provenance)

### Fee-Viability & Crypto Context
- **Objective**: Risk-capped cost model for fee-viability pre-screening, shared sizing, streak-based feed freeze, and crypto provenance isolation.
- **Completed Components**:
  - `macros/core/analysis/screener.py` & `macros/core/strategies/sizing.py`: Remodeled `check_fee_viability` using worst-case fill sizing (entry + 0.05% slippage, SL - 0.05% slippage), tick snapping, and exact Upstox statutory fees.
  - `macros/core/data/models.py`: Added `ViabilityObservation` ORM model (`viability_observations` table) to persist every screening evaluation.
  - `macros/core/engine.py`: Auto-clear data feed freeze (`macros:freeze:data_feed`) after 2 consecutive healthy cycles via `macros:data_feed:healthy_streak`. Permanent loss/floor freezes never auto-clear.
  - Crypto provenance: Synthetic data strictly forbidden in paper/live environments. Provenance tags enforced (`upstox_live`, `coindcx`, `coindcx_dev_sim`, `synthetic`). USD/INR conversion rate guard: `CRYPTO_ENABLED=false` until `USDINR_RATE` configured. Purged contaminated crypto Redis keys (`candles:*:*`) on startup.

---

## 0-PREV-0. Previous Session Summary (2026-10-29 — Phase C: Self-Tuning & Memory Architecture)

### Phase C Context
- **Previous phases**: Phase B (P0–R2) fully complete — 183 tests passing.
- **Current focus**: Implement all ❌ Missing and ⚠️ Partial items from the Continuous Self-Tuning & Memory Architecture plan (`docs/self-tuning-plan.md`).
- **Audit result**: ~35% implemented. Key gaps identified, tasks written to TASKS.md.
- **User requirements**:
  - ❶ Learner runs **post-market only** — triggers at **15:30 IST**, runs until bot is stopped
  - ❷ **No data loss on restart** — all learned state persists in PostgreSQL
  - ❸ All 7 plan pillars fully implemented

### Phase C Rules
- DO NOT edit `.env`
- `ruff` + `mypy` clean, no new pip dependencies
- Learner writes ONLY to PostgreSQL — never to `config.py` or `.env`
- `BypassSandbox: true` required for all commands on Windows
- `PYTHONPATH="."` required for all pytest runs
- Run `alembic upgrade head` after each migration file created
- Tests first — write test before or alongside each component

### Phase C Status & Completed Work
- **C-P1.1 COMPLETE**: Added 7 missing self-tuning configuration fields to `macros/config.py` with safe defaults (`ROLLBACK_WINDOW_TRADES=40`, `ROLLBACK_ABS_TOLERANCE_R=0.35`, `PARAM_DRIFT_CAP_PCT=0.30`, `LEARNER_COOLDOWN_DAYS=5`, `MAX_TRADES_PER_DAY=6`, `SHADOW_WEIGHT=0.5`, `PARAM_CONSTRAINTS`).
- **C-P1.2 COMPLETE**: Created Alembic migration `009_self_tuning_schema` at `migrations/versions/20261029_09_009_self_tuning_schema.py` creating `params_versions`, `learner_runs`, adding 5 columns to `predictions` (`is_shadow`, `cost_r`, `breakeven_p`, `params_version`, `is_fault`), and adding `extra_data` to `learner_parameters`.
- **C-P1.3 COMPLETE**: Added ORM declarative models `ParamsVersion` and `LearnerRun` to `core/data/models.py`. Extended `Prediction` with the 5 new mapped columns. Added `extra_data` column to `LearnerParameter`.
- **C-P2.1 COMPLETE**: Created `core/learner/constraints.py` (`ConstraintChecker`) validating cross-parameter invariants before any parameter write. Tested in `tests/test_constraint_checker.py` (3/3 passed).
- **C-P2.2 COMPLETE**: Created `core/learner/shadow_resolver.py` (`ShadowResolver`) simulating non-executed proposals using next-candle Open + 0.05% slippage, SL-first intra-candle sequencing rule, and Brier score overconfidence fault tagging (>0.35). Tested in `tests/test_shadow_resolver.py` (3/3 passed).
- **C-P2.3 COMPLETE**: Created `core/learner/idle_backtester.py` (`IdleBacktester`) implementing stationary 5-day block bootstrap (200 replications, 90-day window) with look-ahead invariance validation.
- **C-P2.4 COMPLETE**: Added `DualGateRollback` and `RollbackDecision` to `core/learner/rollback.py`. Implements plan-spec R-denominated dual-gate (`ΔR < -0.35R` AND `LCB_95%(ΔR) < 0` over 40-trade window). Tested in `tests/test_dual_gate_rollback.py` (3/3 passed).
- **C-P3.1 COMPLETE**: Extended `StrategyBandit` in `core/learner/bandit.py` with Empirical-Bayes hyper-prior pooling across `(strategy, regime_label, vol_bucket)` triplets (`update_pooled()`), volatility bucketing helper `get_vol_bucket()`, and state persistence (`persist_state()` and `load_state()`) using `learner_parameters.extra_data`. Tested in `tests/test_bandit_persistence.py` (3/3 passed).
- **C-P3.2 COMPLETE**: Added `GridOptimizer` and `GridProposal` to `core/learner/optimizer.py` with 12-pair discrete grid over `(atr_sl_mult, rr_ratio)` and One-Change-Per-Run enforcement. Tested in `tests/test_grid_optimizer.py` (3/3 passed).
- **C-P3.3 COMPLETE**: Hardened `core/learner/service.py`: fail-loud `logger.error` on DB hydration failure, `self._db_hydrated` flag, constraint validation before DB history commits, and `get_active_version()` helper.
- **C-P3.4 COMPLETE**: Implemented full funnel logging in `core/strategies/runner.py`. Splits cycle proposals into top-5 (`is_shadow=False`) and remainder (`is_shadow=True`), calculates per-proposal `cost_r` and `breakeven_p`, tags `params_version`, and persists all to `predictions`.
- **C-P4.1 COMPLETE**: Implemented `core/learner/orchestrator.py` (`LearnerOrchestrator`). Coordinates the 9-step nightly cycle: cooldown check, R-series extraction, shadow resolution, EB bandit update, grid optimization, dual-gate rollback check, version snapshot commit/revert, advisory idle backtest, and `learner_runs` audit logging. Tested in `tests/test_learner_orchestrator.py` (4/4 passed).
- **C-P4.2 COMPLETE**: Implemented `core/learner/scheduler.py` (`PostMarketScheduler`) running daily at 15:30 IST until container shutdown. Tested in `tests/test_post_market_scheduler.py` (4/4 passed).
- **C-P4.3 COMPLETE**: Wired `PostMarketScheduler` as an autonomous `asyncio.create_task` background worker in `core/main.py`.
- **C-R3 COMPLETE**: All 7 new test files pass (23/23 tests pass 100%).

---

## 0-PREV. Previous Session Summary (2026-10-29 — Phase B: Diagnostics & Hardening)
- User issued **"go"** to execute Phase B fixes one at a time according to `.agent/TASKS.md`.
- Mode: **Tests first**, show diff summary after each task, update `.agent/TASKS.md` and `.agent/MEMORY.md` after each task.
- Rules:
  - DO NOT edit `.env`
  - DO NOT modify risk-guard/exec containers for P1 without explicit user approval (proposal first)
  - `ruff` + `mypy` clean, no new dependencies
- **Task P0 COMPLETE**:
  - Implemented `macros/utils/logging_filter.py` with `SecretRedactionFilter` and `configure_logging_redaction()`.
  - Mutes `httpx`, `httpcore`, and `urllib3` to `WARNING`.
  - Sanitizes Discord webhook tokens, bearer tokens, database passwords in URLs, and all `SecretStr` / secret env var values.
  - Attached filter to entry points: `core/main.py`, `risk_guard/main.py`, `exec/main.py`, `dashboard/app.py`.
  - Test suite `tests/test_log_redaction.py` (5 unit tests) passing 100%. `ruff` clean.
- **Task P1 COMPLETE**:
  - Re-architected `risk_guard/main.py` as an isolated FastAPI HTTP microservice holding `RISK_SIGNING_KEY`.
  - Built `risk_guard/client.py` (`RemoteRiskGuardClient`) for `macros-core` to request evaluation/signing over private HTTP network.
  - Stripped `RISK_SIGNING_KEY` from `macros-core` environment in `docker-compose.yml`.
  - Updated `core/engine.py` to route orders through remote risk guard.
  - Unit tests `tests/test_signing_isolation.py` (4 tests) passing 100%.
- **Task P2 COMPLETE**:
  - Implemented account-wide multi-currency margin and gross leverage exposure gates in `risk_guard/caps.py` (`check_account_exposure`).
  - Added `open_positions_notional` and `open_positions_used_margin` tracking across `guard.py`, `client.py`, and `risk_guard/main.py`.
  - Updated `core/engine.py` to compute notional & margin from active DB positions and track running cycle totals.
  - Unit tests `tests/test_account_exposure.py` (7 tests) passing 100%.
- **Task P3 COMPLETE**:
  - Added `QUOTE_MAX_AGE_SEC` (default 600s) to `config.py`.
  - Updated `PositionManager.get_market_data()` to return `(live, high, low, source_ts, is_stale)`.
  - In `PositionManager.scan_open_positions()`, if quote is stale: logged warning, dispatched amber Discord alert, skipped SL/TP/trailing stop evaluation without entry price fallback.
  - Unit tests `tests/test_stale_quotes.py` (4 tests) passing 100%.
- **Task P4 COMPLETE**:
  - Pre-filtered raw proposals through `evaluate_cost_gate()` before sending to LLM enrichment in `core/engine.py`.
  - Added slippage handling in `risk_guard/shrink.py` (`risk_per_unit = |price - sl| + slippage_per_unit`).
  - Unit tests `tests/test_cost_gate.py` (3 tests) passing 100%.
- **Task P5 COMPLETE**:
  - Fixed typo in `README.md` (daily P&L limit bar label synced to canonical ₹1,000).
  - Clarified description strings in `config.py` for canonical ₹10,000 / ₹1,000 / ₹8,000 limits.
  - Documented canonical limits in `macros/.env.example`.
- **Task P6 COMPLETE**:
  - Registered all missing self-tuning strategies (ORB, VWAPPullback, GapAndGo, DonchianBreakout, SectorRS, SqueezeBreakout) in `TradingEngine.strategies` in `core/engine.py`.
  - Implemented top-10 confidence shortlisting before LLM enrichment.
  - Parallelized LLM proposal enrichment with `ThreadPoolExecutor`.
  - Wired `persist_decisions()` to save all allocator approval and rejection reasons to DB.
  - Enforced 240s cycle budget (`asyncio.wait_for`) and overlap prevention (`is_cycle_running`) in `core/main.py`.
- **Task P7 COMPLETE**:
  - Added `stop_grace_period: 30s` to `postgres` service in `docker-compose.yml`.
  - Added `depends_on: postgres` and `redis` with `condition: service_healthy` to `macros-exec`.
  - Verified and fixed `Position.is_open` query bug in `core/engine.py`.
  - Fixed quantity labeling in `PositionManager` to display "units" for crypto and "shares" for equity.
  - Updated `login/ip_guard.py` to explicitly warn on `UPSTOX_WHITELISTED_IP=0.0.0.0` in paper/dev and refuse/freeze in live mode.
  - Unit tests `tests/test_ops_hardening.py` (3 tests) passing 100%.
- **Task R1 COMPLETE**:
  - Created `macros/tests/test_regression_suite.py` with 6 critical regression scenarios:
    1. LT short entry fee verification (SELL 14 @ ₹3,509.69, intraday -> brokerage ₹20.00, STT ₹12.28, exchange ₹1.70, SEBI ₹0.05, GST ₹3.91, stamp ₹0 -> total ₹37.94 +/- 0.01).
    2. SOL cost_R ~0.69 vetoed with `edge_below_cost` (BUY 54 @ 182.39, 0.2% fee + 0.05% slippage/leg, SL 181.07 -> cost_R 0.69 > max 0.25).
    3. Sizing test: SOL request 162 shrinks to 54 under 1x capital cap (floor(10,000 / 182.39)).
    4. Account-wide exposure test: open SOL 54 @ 182.39 (1x) rejects new LT SELL @ 3,509.69 at 5x due to account margin constraint breach (total margin ₹19,676 > ₹10,000 equity; free cash ~₹151 < required margin ₹9,827).
    5. Stale quote test: frozen price > 10 min flags position stale, skips SL/TP/trailing stop evaluation, sends Discord alert.
    6. Secret redaction test: Discord webhook token and sensitive secret env values redacted in log records.
  - All 6 tests passing 100%.
- **Task R2 COMPLETE**:
  - Verified `ruff check` on modified files: all Phase B files (`utils/logging_filter.py`, `risk_guard/main.py`, `risk_guard/client.py`, `risk_guard/caps.py`, `risk_guard/guard.py`, `risk_guard/shrink.py`, `exec/fees.py`, `core/main.py`, `login/ip_guard.py`, `tests/test_regression_suite.py`, etc.) pass cleanly.
  - Verified `mypy` clean on all new/modified Phase B modules.
  - Zero new pip packages/dependencies added.
  - Full Phase B + Regression test suite (32 tests) passing 100%.

- **Market-Hours and Off-Hours Learning Architecture (Session 2026-10-29)**:
  - `macros/core/learner/scheduler.py`: Added `is_market_open(now)`. Enhanced `PostMarketScheduler`:
    - `09:00 - 15:30 IST` (Market Hours): `TradingEngine` executes active 5-minute decision cycles (`run_cycle()`), while `PostMarketScheduler` waits for market close.
    - `15:30 - 09:00 IST` (Off-Market / Evening starts like 7 PM): `TradingEngine` idles cleanly without generating false off-hours orders. `PostMarketScheduler` immediately executes the daily post-market learning run (`run_once()`) and initiates continuous off-market strategy backtesting & threshold optimization (`run_idle_backtest_sweep()`) across candle blocks, evaluating `sl_multiplier`, `tp_multiplier`, and `confidence_threshold` to persist optimal parameters before next session open.
  - `macros/core/learner/orchestrator.py`: Implemented `run_idle_backtest_sweep()`: pulls candle blocks, evaluates grid candidates using stationary block bootstrap via `IdleBacktester`, verifies relational constraints via `ConstraintChecker`, and commits improved thresholds to `learner_parameters`.
  - `macros/core/main.py`: Checked `is_market_open(now_ist)` before `engine.run_cycle()`. During off-market hours, `TradingEngine` idles with informative logs while learning runs continuously in the background.
  - `tests/test_post_market_scheduler.py` and `tests/test_learner_orchestrator.py` passing 100%.

## 0.1 Previous Session Summary (2026-10-29 — Self-Tuning I1–I13)
**Tasks I12 + I13 COMPLETE. All implementation tasks done.**

### I12 — Full Validation Results
- **383 passed, 18 skipped, 0 failed** (401 tests, excl. slow `test_phase12_evaluation.py`)
- 3 pre-existing bugs identified and fixed:
  1. **`risk_guard/compliance.py::validate_leverage`** — `MAX_LEVERAGE` cap was applied to `EQUITY/MIS` orders too. Fixed: cap now only enforced for `segment="CRYPTO"`.
  2. **`core/research/devils_advocate.py::SENSITIVE_PATTERNS`** — `\bbalance\b` regex was missing; "current balance: ₹50,000" leaked through the security gate. Fixed: added pattern.
  3. **`tests/test_phase0_config.py::test_defaults_match_stated_values`** — test had stale PRD v0 values (₹1,000 / ₹100 / ₹800); actual `.env` has ₹10,000 / ₹1,000 / ₹8,000. Test corrected.
- `ruff check` on our new/modified files: 1 E501 in `compliance.py` fixed (signature reformatted); remaining violations are all pre-existing across the codebase.

### I13 — README Updated
- `README.md` updated: 7 strategies table, self-tuning plumbing section, corrected config defaults, corrected capital values.

## 1. Discovered Repo Names & Paths
- Core repository root: `d:\project\Marcos`
- Core Python package: `macros` (contains `core`, `exec`, `risk_guard`, `dashboard`, `config.py`, etc.)
- Docs directory: `d:\project\Marcos\docs` (contains `Architecture.md`, `Design.md`, `Memory.md`, `PRD.md`, `Paper_Evaluation_Report.md`, `Phases.md`, `Rules.md`, `self-tuning-plan.md`)
- Security packs directory: `d:\project\Marcos\brain\security` (contains `attack-surface.md`, `secrets.md`, `security-checklist.md`, `threat-model.md`)
- Graphify artifacts: `d:\project\Marcos\graphify-out` (`graph.json`, `graph.html`, `GRAPH_REPORT.md` - 2,297 nodes, 3,668 edges, 174 communities)

## 2. Identified Schema & Model Mappings (Verified)
- **Learner tables currently in DB**:
  - `learner_parameters` (columns: `id`, `param_name`, `param_scope`, `current_value`, `min_bound`, `max_bound`, `version`, `updated_at`)
  - `learner_history` (columns: `id`, `param_name`, `param_scope`, `old_val`, `new_val`, `step_size`, `reason`, `performance_delta`, `status`, `version`, `created_at`)
  - `predictions` (columns: `id`, `cycle_id`, `symbol`, `strategy_name`, `predicted_confidence`, `predicted_direction`, `actual_outcome`, `realized_pnl`, `brier_score`, `created_at`, `resolved_at`)
  - `backtest_runs` & `backtest_trades`
- **Proposal model**: `macros.core.strategies.proposal.Proposal` (missing `product: str`, currently has `strategy`, `symbol`, `side`, `entry_price`, `sl`, `tp`, `requested_qty`, `risk_pct`, `confidence`, `reasoning`, `regime_label`, `sector`, `proposal_id`, `cycle_id`, `ts`).
- **Indicator Snapshot**: `TechnicalSnapshot` in `macros/core/analysis/indicators.py` (fields: `symbol`, `ema_9`, `ema_21`, `ema_50`, `rsi_14`, `atr_14`, `atr_pct`, `vwap`, `donchian`, `last_close`).
  - *Missing snapshot fields*: `adx_14`, `keltner_upper/lower`, `gap_pct`, `volume_ratio_20`, `sector_return_12`, and `daily_bars`.
- **Strategy base class**: `macros.core.strategies.base.BaseStrategy` (`generate(symbol, snapshot, regime) -> Proposal | None`). Pure function.
- **Allocator**: `macros/core/strategies/allocator.py` (`ProposalAllocator`).
- **Fee engine**: `macros/exec/fees.py` (`calculate_intraday_fees`, `calculate_single_leg_fee`, `calculate_round_trip_fees`, `evaluate_cost_gate`).
- **Risk Guard**: `macros/risk_guard/compliance.py` (`ComplianceValidator`), `macros/risk_guard/caps.py` (`RiskCapsValidator`), `macros/risk_guard/signer.py`.
- **Broker & Positions**: `macros/exec/paper_broker.py`, `macros/exec/position_manager.py`.

## 3. Workstream Execution Log

### Task I1 (COMPLETED)
- **What Changed**:
  - `macros/config.py`: Added `INTRADAY_ENABLED: bool = True`, `MULTIDAY_ENABLED: bool = False`, `CRYPTO_ENABLED: bool = False`, `CRYPTO_MAX_LEVERAGE: float = 5.0`.
  - Added `@model_validator(mode="after")` `validate_at_least_one_mode_enabled` ensuring startup aborts if all 3 modes are false.
  - `macros/.env.example`: Added `# ─── Trading modes ───` section with default values.
  - `macros/tests/test_phase0_config.py`: Added `TestTradingModeFlags` verifying defaults, startup refusal when all modes are false, and single-mode allowance.
- **Test Results**:
  - `pytest tests/test_phase0_config.py -k TestTradingModeFlags` passed (3 passed in 0.61s).
- **User Action Needed**:
  - Add mode flags to your `macros/.env`.

### Task I2 (COMPLETED)
- **What Changed**:
  - `macros/config.py`: Added `COINDCX_TAKER_FEE_PCT`, `COINDCX_MAKER_FEE_PCT`, `COINDCX_GST_PCT`, `COINDCX_TDS_PCT`, `COINDCX_FUNDING_PCT`, `COINDCX_SLIPPAGE_PCT` (all default `None`), and `MAX_COST_R = 0.25`.
  - `macros/exec/fees.py`:
    - Implemented `calculate_round_trip_fees()` supporting all 3 profiles (`equity_intraday`, `equity_delivery` with ₹20 DP fee on sell, and `crypto` with `is_crypto_fee_configured()` guard).
    - Added `calculate_expectancy(p, rr, c)` and `calculate_breakeven_p(rr, c)`.
    - Added `evaluate_cost_gate()` with generic formulas ($cost\_pct = \text{fee} / \text{notional}$, $stop\_pct = |\text{entry}-\text{sl}|/\text{entry}$, $cost\_R = cost\_pct / stop\_pct$, $min\_stop\_pct = cost\_pct / 0.25$, veto if $cost\_R > 0.25$ or $E \le 0$).
    - Preserved backwards-compatible `calculate_intraday_fees()` and `calculate_single_leg_fee()`.
  - `macros/tests/test_cost_model.py`: Comprehensive test suite verifying all 10 requirements:
    - 5,000 leg intraday = 13.619 (+/-0.01)
    - 100 sh @500 buy, @520 sell = ~66
    - 5 @ 1,000 delivery = 81.97 (+/-0.02)
    - 1 @ 1,000 delivery = ~73.03
    - Expectancy at $RR=2, c=0.25$ ($p=0.40 \to -0.05R, 0.45 \to +0.10R, 0.50 \to +0.25R$)
    - Breakeven win rate $p^* = (1+c)/(1+RR) = 1.25/3 = 0.4167$
    - Gate boundaries: 1.08% stop rejects, 1.10% passes
    - Sizing: price 500, stop 1.1%, $r=30 \to$ cost ~6.81 ~ 0.25R
    - Delivery at ₹1,000 capital: 4% stop vetoed with `edge_below_cost`
    - Crypto unset: vetoed with `crypto_fees_unset`
- **Test Results**:
  - `pytest tests/test_cost_model.py -v --no-cov` passed (10 passed in 0.85s).
  - Existing `test_phase2_safety.py` and `test_phase9_crypto_multiday.py` fee tests verified compatible.

### Task I3 (COMPLETED)
- **What Changed**:
  - `macros/core/strategies/sizing.py`:
    - Implemented `wilson_score_lower_bound(wins, total, z=1.95996)`: 95% Wilson score interval lower bound clamped to [0.0, 1.0].
    - Implemented `calculate_kelly_fraction(p, rr, c)`: $b = (RR - c)/(1 + c)$, $f = p - (1-p)/b$ clamped to $\ge 0.0$.
    - Implemented `calculate_risk_budget()`: under 20 trades uses prior $p=0.40, r = 1\%$ of equity; at or above 20 trades uses rolling last 50 trades Wilson lower bound + quarter-Kelly capped by `MAX_RISK_PER_TRADE_PCT`.
    - Updated `size_proposal()`:
      - Formula: $qty = \lfloor r / (price \times stop\_pct) \rfloor = \lfloor r / |entry - sl| \rfloor$.
      - Product notional caps: `equity_intraday` $\le \text{equity} \times \text{leverage}$; `equity_delivery` $\le \text{equity}$; `crypto` $\le \text{equity} \times \min(\text{leverage}, \text{crypto\_leverage})$.
      - Rejections: $qty < 1$ or $qty < min\_lot$ (or crypto min lot) or negative edge ($r \le 0$) sets $qty=0$ and `rejection_reason="size_below_min"`.
      - Backwards-compatible: if trade history and risk_inr are omitted, legacy `equity * max_risk_pct / 100` is used.
    - Added `rejection_reason`, `notional`, `effective_p`, and `kelly_f` fields to `SizingResult`.
  - `macros/tests/test_sizing.py`:
    - 14 comprehensive unit tests verifying Wilson score interval bounds & monotonicity, Kelly fraction edge bounds, under-20 prior budget vs Wilson-Kelly budget, product notional caps, `size_below_min` rejections, backwards compatibility, and prompt worked example:
      - price 500, stop 1.1% (5.5), $r=30 \implies qty=5$, notional 2,500, round-trip cost = 6.81 INR $\approx 0.25R$.
- **Test Results**:
  - `pytest tests/test_sizing.py` passed (14 passed in 0.90s).
  - Full suite `test_sizing.py`, `test_cost_model.py`, `test_phase0_config.py`, `test_phase4_strategies.py` passed (93 passed in 2.55s).

### Task I4 (COMPLETED)
- **What Changed**:
  - `macros/core/strategies/proposal.py`: Added self-tuning metadata fields with default values: `product = "equity_intraday"`, `rr = 2.0`, `cost_r = 0.0`, `p_star = 0.0`.
  - `macros/core/analysis/indicators.py`:
    - Implemented `adx()` (Wilder's 14-period Average Directional Index).
    - Implemented `bollinger_bands()` and `keltner_channels()`.
    - Extended `TechnicalSnapshot` with backward-compatible defaults for: `adx_14`, `daily_atr_pct`, `opening_range_high`, `opening_range_low`, `volume_ratio_20`, `ema_20`, `low`, `high`, `is_bullish_reversal`, `is_bearish_reversal`, `gap_pct`, `first_15m_volume_ratio`, `sector_rs_zscore`, `sector_bullish`, `bb_upper`, `bb_lower`, `keltner_upper`, `keltner_lower`, `is_squeeze`, `squeeze_released`, `momentum_12`, `sma_20`, `z_score_20`, `rsi_2`, `donchian_20_high`, `donchian_20_low`, `donchian_10_low`, `atr_14_daily`.
  - `macros/exec/fees.py`:
    - Updated `evaluate_cost_gate()` signature to accept keyword aliases `sl` / `sl_price`, `tp` / `tp_price`, and default `qty = 1`.
  - `macros/core/strategies/orb.py`:
    - Implemented Strategy 1 `ORBStrategy(BaseStrategy)` (version "1.0.0", supported_products=["equity_intraday"]):
      - Range = first 3 five-min candles (`opening_range_high`, `opening_range_low`).
      - Long signal: `close > opening_range_high` and `volume > 1.5x avg(20)`. SL = `opening_range_low`, TP = 2R.
      - Short signal: `close < opening_range_low` and `volume > 1.5x avg(20)`. SL = `opening_range_high`, TP = 2R.
      - Gate checks: trend regime only (`ADX(14) > 25.0`), `daily_atr_pct >= 2.0%`, cost gate passed, range% >= min_stop_pct, Wilson-Kelly sizing.
  - `macros/tests/test_strategy_orb.py`:
    - 10 unit tests: Long breakout, Short breakout, inside range, volume filter, ADX 22 regime gate, daily ATR filter, cost gate tiny range veto, crypto symbol block, property test `cost_r <= MAX_COST_R`, and look-ahead invariance test.
- **Test Results**:
  - `pytest tests/test_strategy_orb.py` passed (10 passed in 3.86s).
  - Full suite passed (103 passed in 2.04s).

### Task I5 (COMPLETED)
- **What Changed**:
  - `macros/core/strategies/vwap_pullback.py`:
    - Implemented Strategy 2 `VWAPPullbackStrategy(BaseStrategy)` (version "1.0.0", supported_products=["equity_intraday", "crypto"]):
      - Long signal: `EMA20 > EMA50`, `close > VWAP`, `low <= VWAP + 0.25*ATR`, bullish reversal candle. `SL = VWAP - 1.0*ATR`, `TP = 2R`.
      - Short signal: `EMA20 < EMA50`, `close < VWAP`, `high >= VWAP - 0.25*ATR`, bearish reversal candle. `SL = VWAP + 1.0*ATR`, `TP = 2R`.
      - Product routing: checks `INTRADAY_ENABLED` for equities, `CRYPTO_ENABLED` + `is_crypto_fee_configured()` for crypto (logs `crypto_fees_unset` if unconfigured).
      - Gates: trend regime (`ADX(14) > 25.0`), `daily_atr_pct >= 2.0%`, cost gate (`cost_R <= 0.25`), Wilson-Kelly sizing.
  - `macros/tests/test_strategy_vwap_pullback.py`:
    - 10 unit tests: Long pullback signal, Short pullback signal, EMA misalignment veto, shallow pullback veto, ADX 22 choppy regime veto, daily ATR filter veto, crypto fees unset veto, crypto configured allowance with lot sizing, property test `cost_r <= MAX_COST_R`, and look-ahead invariance test.
- **Test Results**:
  - `pytest tests/test_strategy_vwap_pullback.py` passed (10 passed in 0.93s).
  - Full suite passed (113 passed in 1.63s).

### Task I6 (COMPLETED)
- **What Changed**:
  - `macros/core/strategies/gap_and_go.py`:
    - Implemented Strategy 3 `GapAndGoStrategy(BaseStrategy)` (version "1.0.0", supported_products=["equity_intraday"]):
      - Gap filter: `|gap%| >= 1.5%`.
      - First 15-min volume filter: `first_15m_volume >= 2.0x 20-day avg first-15-min volume`.
      - Long signal: `gap% >= 1.5%`, `close > first_15m_high`, `BULLISH_TREND`. `SL = first_15m_low`, `TP = 2R`.
      - Short signal: `gap% <= -1.5%`, `close < first_15m_low`, `BEARISH_TREND / RISK_OFF`. `SL = first_15m_high`, `TP = 2R`.
      - Gates: trend regime (`ADX(14) > 25.0`), `daily_atr_pct >= 2.0%`, cost gate (`cost_R <= 0.25`), Wilson-Kelly sizing.
  - `macros/tests/test_strategy_gap_and_go.py`:
    - 10 unit tests: Long gap & go signal, Short gap & go signal, small gap veto, insufficient volume surge veto, inside range veto, ADX 22 choppy regime veto, daily ATR filter veto, crypto symbol block, property test `cost_r <= MAX_COST_R`, and look-ahead invariance test.
- **Test Results**:
  - `pytest tests/test_strategy_gap_and_go.py` passed (10 passed in 1.02s).
  - Full suite passed (123 passed in 1.87s).

### Task I7 (COMPLETED)
- **What Changed**:
  - `macros/core/strategies/sector_rs.py`:
    - Implemented `compute_cross_sectional_zscores(rs_by_symbol)` helper for computing standardized RS z-scores across scanned peer stocks.
    - Implemented Strategy 4 `SectorRSStrategy(BaseStrategy)` (version "1.0.0", supported_products=["equity_intraday"]):
      - Long signal: `z > 1.0` and `sector_bullish` (BULLISH_TREND). `SL = entry - 1.5*ATR(15m)`, `TP = entry + 2.0*stop_dist` (2R).
      - Short signal: `z < -1.0` and `not sector_bullish` (BEARISH_TREND/RISK_OFF). `SL = entry + 1.5*ATR(15m)`, `TP = entry - 2.0*stop_dist` (2R).
      - Filters: trend regime (`ADX(14) > 25.0`), `daily_atr_pct >= 2.0%`, cost gate (`cost_R <= 0.25`), and Wilson-Kelly sizing.
  - `macros/tests/test_strategy_sector_rs.py`:
    - 10 unit tests: cross-sectional z-score math, Long signal, Short signal, sub-threshold z-score veto, sector misalignment veto, ADX 22 choppy regime veto, daily ATR filter veto, crypto symbol block, property test `cost_r <= MAX_COST_R`, and look-ahead invariance test.
- **Test Results**:
  - `pytest tests/test_strategy_sector_rs.py` passed (10 passed in 1.08s).
  - Full suite passed (133 passed in 2.00s).

### Task I8 (COMPLETED)
- **What Changed**:
  - `macros/core/strategies/squeeze_breakout.py`:
    - Implemented Strategy 5 `SqueezeBreakoutStrategy(BaseStrategy)` (version "1.0.0", supported_products=["equity_intraday", "crypto"]):
      - Squeeze status: checks `is_squeeze` and whether Bollinger Bands(20, 2σ) are strictly inside Keltner Channel(20, 1.5*ATR); checks `squeeze_released`.
      - Long breakout: `close > bb_upper`, `momentum_12 > 0`, `BULLISH_TREND`. `SL = max(entry - 1.5*ATR, sma_20)`, `TP = 2R`.
      - Short breakout: `close < bb_lower`, `momentum_12 < 0`, `BEARISH_TREND / RISK_OFF`. `SL = min(entry + 1.5*ATR, sma_20)`, `TP = 2R`.
      - Supports both `equity_intraday` and `crypto` with `is_crypto_fee_configured()` check.
      - Gates: trend regime (`ADX(14) > 25.0`), `daily_atr_pct >= 2.0%`, cost gate (`cost_R <= 0.25`), and Wilson-Kelly sizing.
  - `macros/tests/test_strategy_squeeze_breakout.py`:
    - 11 unit tests: Long breakout signal, Short breakout signal, still inside squeeze veto, squeeze not released veto, momentum misaligned veto, ADX 22 choppy regime veto, daily ATR filter veto, crypto fees unset veto, crypto configured allowance with lot sizing, property test `cost_r <= MAX_COST_R`, and look-ahead invariance test.
- **Test Results**:
  - `pytest tests/test_strategy_squeeze_breakout.py` passed (11 passed in 1.65s).
  - Full suite passed (144 passed in 3.42s).

### Task I9 (COMPLETED)
- **What Changed**:
  - `macros/core/strategies/mean_reversion.py`:
    - Updated Strategy 6 `MeanReversionStrategy(BaseStrategy)` (version "1.0.0", supported_products=["equity_intraday", "crypto"]):
      - Ranging regime only (`CHOPPY_RANGE`, `LOW_VOL`) with `ADX(14) < 20.0` filter (while preserving legacy backwards compatibility for Phase 4 tests).
      - Long signal: $z < -2.0$ and $\text{RSI}(2) < 10.0$.
      - Short signal: $z > 2.0$ and $\text{RSI}(2) > 90.0$.
      - Stop loss: at $z = \mp 3.0$ or $1.5\times\text{ATR}$ (whichever is tighter/closer to entry), $\ge \text{min\_stop\_pct}$.
      - Take profit: target return to mean $\text{SMA}_{20}$. Vetoes and emits nothing if $\text{Reward:Risk} < 1.5R$.
      - Supports both `equity_intraday` and `crypto` with `is_crypto_fee_configured()` check.
      - Gates: generic cost gate ($\text{cost\_R} \le 0.25$) and Wilson-Kelly sizing.
  - `macros/tests/test_strategy_mean_reversion.py`:
    - 11 unit tests: Long signal with $z < -2$ and $\text{RSI}(2) < 10$, Short signal with $z > 2$ and $\text{RSI}(2) > 90$, insufficient RR ratio ($< 1.5R$) veto, sub-threshold $z$-score veto, sub-threshold RSI veto, ADX 20 regime gate veto, trend regimes veto, crypto fees unset veto, crypto configured allowance with lot sizing, property test `cost_r <= MAX_COST_R`, and look-ahead invariance test.
- **Test Results**:
  - `pytest tests/test_strategy_mean_reversion.py` passed (11 passed in 0.98s).
  - Full suite passed (155 passed in 2.11s).

### Task I10 (COMPLETED)
- **What Changed**:
  - `macros/core/strategies/donchian_breakout.py`:
    - Implemented Strategy 7 `DonchianBreakoutStrategy(BaseStrategy)` (version "1.0.0", supported_products=["equity_delivery", "crypto"]):
      - Long breakout: `close > donchian_20_high`, `BULLISH_TREND`. $\text{SL} = \max(\text{entry} - 2.0\times\text{ATR}, \text{donchian\_10\_low})$, $\text{TP} = 3R$.
      - Short breakout: `close < donchian_20_low`, `BEARISH_TREND / RISK_OFF` — strictly permitted ONLY for crypto. Delivery shorting is strictly blocked.
      - Sizing with delivery leverage cap (1.0) and passing sized quantity to cost gate (ensuring fixed ₹20 DP fee is accurately accounted for against trade notional).
      - Multiday mode check: requires `settings.MULTIDAY_ENABLED=True` for delivery and `settings.CRYPTO_ENABLED=True` + `is_crypto_fee_configured()` for crypto.
      - Filters: trend regime (`ADX(14) > 25.0`), `daily_atr_pct >= 2.0%`, cost gate ($\text{cost\_R} \le 0.25$).
  - `macros/tests/test_strategy_donchian_breakout.py`:
    - 11 unit tests: Equity delivery long breakout, equity delivery short strictly blocked, crypto short breakout allowed, multiday disabled blocks equity, inside channel veto, ADX 25 regime gate veto, daily ATR filter veto, delivery small capital DP cost veto, crypto fees unset veto, property test `cost_r <= MAX_COST_R`, and look-ahead invariance test.
- **Test Results**:
  - `pytest tests/test_strategy_donchian_breakout.py` passed (11 passed in 1.12s).
  - Full regression suite passed (166 passed in 2.19s).

### Task I11 (COMPLETED)
- **What Changed**:
  - `macros/config.py`:
    - Added 7 strategy enable flags: `STRATEGY_ORB_ENABLED`, `STRATEGY_VWAP_PULLBACK_ENABLED`, `STRATEGY_GAP_AND_GO_ENABLED`, `STRATEGY_SECTOR_RS_ENABLED`, `STRATEGY_SQUEEZE_BREAKOUT_ENABLED`, `STRATEGY_MEAN_REVERSION_ENABLED`, `STRATEGY_DONCHIAN_BREAKOUT_ENABLED` (all default True).
    - Extended `PARAM_BOUNDS` with bounds for the 7 strategies (`orb_range_bars`, `orb_volume_mult`, `vwap_pullback_atr_mult`, `gap_min_pct`, `sector_rs_zscore_thresh`, `squeeze_keltner_mult`, `mean_reversion_z_thresh`, `mean_reversion_rsi_low`, `mean_reversion_rsi_high`, `donchian_period`, `max_hold_days`).
  - `macros/.env.example`: Added the 7 strategy enable flags.
  - `macros/core/strategies/runner.py`:
    - Registered all 7 pure strategies in `_BUILTIN_STRATEGIES` alongside legacy `momentum` and `breakout`.
    - Added `_STRATEGY_ENABLE_FLAGS` map and filtered out disabled strategies in `runner.run()`.
  - `macros/core/learner/bandit.py`:
    - Set `DEFAULT_STRATEGY_NAMES` to all 7 strategies.
    - Added `initial_weights()` returning exact equal starting weights (1/7 each, summing to 1.0).
    - Handled arbitrary number of arms in `sample_weights()` with dynamic floor budget.
  - `macros/exec/fees.py`:
    - Added `product` keyword alias to `calculate_round_trip_fees()`.
  - `macros/core/backtest/engine.py`:
    - Added `product: str = "equity_intraday"` to `BacktestPosition`.
    - Replaced intraday-only fee calculation with `calculate_round_trip_fees()` supporting all product profiles.
  - `macros/core/learner/reporter.py`:
    - Added `send_promotion_report()` to dispatch strategy promotion/unproven readiness status to Discord with green/amber embeds.
  - `macros/dashboard/data_access.py`:
    - Added `get_strategy_promotion_status()` to fetch paper-trade promotion evaluation for all registered strategies.
  - `macros/tests/test_plumbing.py`:
    - 10 comprehensive tests verifying strategy registration, enable flag filtering, PARAM_BOUNDS, bandit equal starting weights, backtester cost engine parity, promotion gate criteria (>=100 trades, E>0, PF>1.3 -> PROMOTED; else UNPROVEN), 5 rejection reasons coverage, Discord alerts, and dashboard data access.
- **Test Results**:
  - `pytest tests/test_plumbing.py` passed (10 passed in 1.49s).
  - Full regression suite passed (183 passed in 3.43s across 13 test files; 8 passed in 2.38s in test_phase7_backtest.py).

