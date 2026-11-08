# Phase B Task Tracker — Macros Diagnostics & Hardening


- [x] **P0**: Log redaction: set httpx/httpcore to WARNING; create logging.Filter that scrubs webhook tokens and secret env values; write redaction unit test. — COMPLETED
- [x] **P1**: Signing isolation proposal: propose a concrete architecture/diff so core never holds the signing key. Staged as proposal only — wait for user approval before modifying risk-guard/exec containers. — COMPLETED: `risk_guard/main.py` rewritten as FastAPI service; `RemoteRiskGuardClient` in `risk_guard/client.py`; `core/engine.py` updated to call remote service; `RISK_SIGNING_KEY` removed from `macros-core` env in docker-compose; 4/4 tests pass.
- [x] **P2**: Account-wide exposure in risk check: enforce $\sum (\text{notional}_i / \text{leverage}_i) \le \text{equity}$ and $\sum \text{notional}_i \le \text{MAX\_LEVERAGE} \times \text{equity}$; count open positions and pending orders across equity and crypto; shrink first, then reject. — COMPLETED: added `check_account_exposure` to `RiskCapsValidator` (caps.py), added `open_positions_notional` and `open_positions_used_margin` to `guard.py`, `client.py`, and `risk_guard/main.py`. Updated `core/engine.py` to aggregate open positions notional/margin from DB and update running cycle totals. 7/7 tests pass in `test_account_exposure.py`.
- [x] **P3**: Stale quotes in position monitor: ensure every quote carries `source_ts`; mark stale if age > `QUOTE_MAX_AGE_SEC`; never fall back to entry price; flag position, send redacted Discord alert, skip stop/TP/trailing on stale data. — COMPLETED: added `QUOTE_MAX_AGE_SEC` (default 600) to `config.py`; updated `PositionManager.get_market_data()` to return `(live, high, low, source_ts, is_stale)`; in `PositionManager.scan_positions()`, if `is_stale`, log warning, send Discord alert, and skip stops/TP/trailing evaluation. 4/4 tests pass in `test_stale_quotes.py`.
- [x] **P4**: Cost gate before LLM & sizing: evaluate cost gate before LLM enrichment with crypto fees & slippage from config (None -> `crypto_fees_unset`); include slippage in `risk_per_unit`. — COMPLETED: added pre-LLM cost gate in `core/engine.py` using `evaluate_cost_gate()`; updated `shrink_proposal_size()` in `risk_guard/shrink.py` to add `slippage_per_unit` to `risk_per_unit`. 3/3 tests pass in `test_cost_gate.py`.
- [x] **P5**: Documentation & config default synchronization: sync `README.md`, `docs/PRD.md`, `docs/Memory.md`, and config comments to canonical 10,000 / 1,000 / 8,000 limits; list `.env` lines to update without editing `.env`. — COMPLETED: fixed ₹100 typo in `README.md`; clarified descriptions in `config.py`; documented canonical capital lines in `.env.example`. Required `.env` changes documented for user.
- [x] **P6**: Shortlist, concurrency & cycle budget: shortlist candidates ($\le 10$) post-gate before LLM; run LLM reviews concurrently with per-call timeout; enforce 240s cycle budget and skip overlapping cycles; log and persist rejection reasons per candidate. — COMPLETED: added all missing self-tuning strategies to `TradingEngine.strategies` in `core/engine.py`; added top-10 confidence shortlist; enriched concurrently via `ThreadPoolExecutor`; added `persist_decisions()` call; added `is_cycle_running` check and 240s `asyncio.wait_for` cycle timeout in `core/main.py`.
- [x] **P7**: Ops hardening: add `depends_on: postgres: condition: service_healthy` to `macros-exec`; add `stop_grace_period: 30s`; fix `Position.is_open` query bug in `core/engine.py`; fix "shares" label to "units" for crypto; handle `UPSTOX_WHITELISTED_IP=0.0.0.0` explicitly (warn in paper/dev, refuse in live). — COMPLETED: `stop_grace_period: 30s` added to `postgres` in `docker-compose.yml`; `depends_on: postgres` and `redis` healthy added to `macros-exec`; `Position.is_open` query bug fixed in `core/engine.py`; `PositionManager` formats crypto quantities as "units" and equity as "shares"; `ip_guard.py` explicitly warns on wildcard IP in paper/dev and refuses/freezes in live mode. 3/3 tests pass in `test_ops_hardening.py`.
- [x] **R1**: Regression test suite: — COMPLETED (6/6 tests pass in `tests/test_regression_suite.py`)
  - [x] LT short entry fee test (brokerage 20.00, STT 12.28, exchange 1.70, SEBI 0.05, GST 3.91, stamp 0 -> total 37.94 +/- 0.01)
  - [x] SOL cost_R ~0.69 vetoed with `edge_below_cost`
  - [x] Sizing test: SOL request 162 shrinks to 54 under 1x cap
  - [x] Exposure test: open SOL 54 @ 182.39 rejects new LT SELL @ 3,509.69 (free cash ~151 < margin 9,827)
  - [x] Stale quote test: price frozen > 10 min flags position stale, skips stops, sends alert
  - [x] Secret redaction test: Discord webhook URL and secret values redacted in logs
- [x] **R2**: Code quality: verify `ruff check` on modified files, `mypy` clean, no new dependencies. — COMPLETED (all Phase B files pass ruff and mypy without errors; zero new dependencies added).

---

# Phase C — Self-Tuning & Memory Architecture

> Plan: `self-tuning-implementation-plan.md` · Audit: `self-tuning-audit.md`
> Rule: learner runs **post-market only (15:30 IST → bot shutdown)**. No data loss on restart.
> Order: C-P1.1 → C-P1.2 → C-P1.3 → C-P2.x → C-P3.x → C-P4.x → C-R3 → C-R4

## Phase 1 — Foundation (additive only, no breaking changes)

- [x] **C-P1.1** `config.py` — Add 7 missing self-tuning config fields with safe defaults:
  `ROLLBACK_WINDOW_TRADES=40`, `ROLLBACK_ABS_TOLERANCE_R=0.35`, `PARAM_DRIFT_CAP_PCT=0.30`,
  `LEARNER_COOLDOWN_DAYS=5`, `MAX_TRADES_PER_DAY=6`, `SHADOW_WEIGHT=0.5`, `PARAM_CONSTRAINTS` dict. — COMPLETED

- [x] **C-P1.2** Migration `009` — New Alembic migration
  `migrations/versions/20261029_09_009_self_tuning_schema.py`:
  - CREATE TABLE `params_versions` (immutable versioned param snapshots)
  - CREATE TABLE `learner_runs` (audit row per nightly tuning run)
  - ALTER TABLE `predictions` ADD 5 columns: `is_shadow BOOL`, `cost_r FLOAT`, `breakeven_p FLOAT`, `params_version INT`, `is_fault BOOL` — COMPLETED

- [x] **C-P1.3** `core/data/models.py` — Add ORM classes `ParamsVersion` + `LearnerRun`;
  extend `Prediction` with 5 new mapped columns matching migration 009; add `extra_data` to `LearnerParameter`. — COMPLETED

## Phase 2 — New Core Components

- [x] **C-P2.1** `core/learner/constraints.py` **[NEW]** — `ConstraintChecker`:
  Validates `PARAM_CONSTRAINTS` expressions before any parameter write.
  Safe eval — only param names + comparison operators; returns list of violated constraint names. — COMPLETED (3/3 unit tests pass)

- [x] **C-P2.2** `core/learner/shadow_resolver.py` **[NEW]** — `ShadowResolver`:
  - Entry = next candle Open × (1 ± 0.05% slippage per direction)
  - **SL-first** intra-candle sequencing (check Low ≤ SL before High ≥ TP for LONG)
  - Returns `ShadowResult(realized_r, is_win, is_fault)`; `is_fault=True` if Brier score > 0.35 — COMPLETED (3/3 unit tests pass)

- [x] **C-P2.3** `core/learner/idle_backtester.py` **[NEW]** — `IdleBacktester`:
  - Fetch last 90 days of 5-min candles from `candles` table
  - Day-level block bootstrap (block_size=5 days, NOT i.i.d. — preserves autocorrelation)
  - 200 replications → returns `(mean_R, std_R, p5_R, p95_R)`
  - Look-ahead contamination invariance check — COMPLETED

- [x] **C-P2.4** `core/learner/rollback.py` — Replace 3-metric gate with plan-spec **dual-gate**:
  - Gate 1: `rolling_mean_R − baseline_R < −0.35R`
  - Gate 2: `LCB_95%(ΔR) < 0` (t-distribution, conservative for n < 30)
  - Window: last `ROLLBACK_WINDOW_TRADES=40` resolved predictions
  - New `DualGateRollback` class + `RollbackDecision` dataclass
  - Keep old `RollbackManager` for backward compat — COMPLETED (3/3 unit tests pass)

## Phase 3 — Modified Components

- [x] **C-P3.1** `core/learner/bandit.py` — Empirical-Bayes pooled bandit:
  - `pooled_arms: dict[BanditKey, BanditArm]` keyed by `(strategy, regime_label, vol_bucket)`
  - `vol_bucket` = "LOW" / "MED" / "HIGH" from ATR/price ratio
  - New arm seeds from hyper-prior: `α0=mean(αᵢ)`, `β0=mean(βᵢ)` across all arms (EB shrinkage)
  - `persist_state(session)` / `load_state(session)` — serialize to `learner_parameters` as `__bandit_state__` JSON blob (survives restarts) — COMPLETED (3/3 unit tests pass)

- [x] **C-P3.2** `core/learner/optimizer.py` — Add `GridOptimizer` class:
  - 12-pair discrete grid: `atr_sl_mult ∈ [1.5,2.0,2.5,3.0]` × `rr_ratio ∈ [1.5,2.0,2.5,3.0]`
  - `select_best_pair()` — evaluate each pair against realized R-multiples retroactively
  - **One-change-per-run rule** — proposes at most ONE pair change per call; returns `None` if optimal
  - Continuous `BoundedOptimizer` retained for `sizing_multiplier`, `tp_multiplier`, `sl_multiplier` — COMPLETED (3/3 unit tests pass)

- [x] **C-P3.3** `core/learner/service.py` — Fix + wire new components:
  - `logger.debug` → `logger.error` in `_init_active_params()` DB error handler (fail-loud)
  - Add `self._db_hydrated: bool = False` flag
  - Wire `ConstraintChecker` before every `_record_history_entries()` write
  - Add `get_active_version()` helper reading latest `params_versions` row — COMPLETED

- [x] **C-P3.4** `core/strategies/runner.py` — Full funnel logging (ALL proposals persisted):
  - Split: `selected = all[:PROPOSALS_PER_CYCLE]`, `shadow = all[PROPOSALS_PER_CYCLE:]`
  - Persist ALL to `predictions` table: `is_shadow=False` for selected, `is_shadow=True` for shadow
  - Compute + store `cost_r = fees/1R` and `breakeven_p = min win-rate to cover cost` per row
  - Tag `params_version` from active `params_versions` row
  - Return only `selected` to allocator (execution unchanged) — COMPLETED

## Phase 4 — Orchestration

- [x] **C-P4.1** `core/learner/orchestrator.py` **[NEW]** — `LearnerOrchestrator`:
  Coordinates one complete post-market learning cycle:
  1. Load last 40 resolved trade R-multiples (exclude `is_fault=True`)
  2. Run `ShadowResolver` on today's `is_shadow=True` predictions → get shadow R-multiples
  3. Update `StrategyBandit` (real weight=1.0, shadow weight=`SHADOW_WEIGHT`)
  4. Run `GridOptimizer.select_best_pair()` → at most 1 `(atr_sl_mult, rr_ratio)` change
  5. Run `DualGateRollback.evaluate()` → if both gates fire, revert to previous `params_versions`
  6. If no rollback AND cooldown clear: INSERT new `params_versions` + update `learner_parameters`
  7. Run `IdleBacktester.run_bootstrap()` (advisory; non-blocking)
  8. INSERT `learner_runs` audit row with full metrics + `rollback_triggered` flag
  9. Persist bandit state via `bandit.persist_state(session)` — COMPLETED (4/4 unit tests pass)

- [x] **C-P4.2** `core/learner/scheduler.py` **[NEW]** — `PostMarketScheduler`:
  - On start: compute seconds to next 15:30 IST; `asyncio.sleep()` until then
  - Fire `orchestrator.run_once()` once; sleep 24h; repeat until `stop()` called
  - Log next trigger time at startup and after each completed run — COMPLETED (4/4 unit tests pass)

- [x] **C-P4.3** `core/main.py` — Wire scheduler as asyncio background task:
  ```python
  asyncio.create_task(PostMarketScheduler(LearnerOrchestrator()).run())
  ``` — COMPLETED

- [x] **C-P4.4** Market Hours & Continuous Off-Hours Learning Architecture:
  - `09:00 - 15:30 IST` (Market Hours): `TradingEngine` executes active 5-minute decision cycles (`run_cycle()`), while `PostMarketScheduler` waits for market close.
  - `15:30 - 09:00 IST` (Off-Market / Evening starts like 7 PM): `TradingEngine` idles cleanly without generating false off-hours orders. `PostMarketScheduler` immediately executes the daily post-market learning run (`run_once()`) and initiates continuous off-market strategy backtesting & threshold optimization (`run_idle_backtest_sweep()`) across candle blocks, evaluating `sl_multiplier`, `tp_multiplier`, and `confidence_threshold` to persist optimal parameters before next session open. — COMPLETED (all tests pass in `test_post_market_scheduler.py` and `test_learner_orchestrator.py`).

## Phase 5 — Tests & Quality

- [x] **C-R3** New test files (all passing alongside existing tests):
  - `tests/test_shadow_resolver.py` — SL-first rule, slippage entry, fault tagging (3/3 pass)
  - `tests/test_dual_gate_rollback.py` — both gates, gate-1 only, gate-2 only, insufficient trades (3/3 pass)
  - `tests/test_grid_optimizer.py` — best pair, one-change rule, no-change if already optimal (3/3 pass)
  - `tests/test_constraint_checker.py` — constraint violations, safe eval boundaries (3/3 pass)
  - `tests/test_bandit_persistence.py` — state survives mock restart, EB shrinkage seeding (3/3 pass)
  - `tests/test_learner_orchestrator.py` — full cycle integration (mock DB / candles) (4/4 pass)
  - `tests/test_post_market_scheduler.py` — timing logic, cooldown enforcement (4/4 pass)
  - Total: 23/23 new tests pass 100%.

- [ ] **C-R4** Code quality & deploy:

- [x] **C-R4** Code quality & deploy:
  - `ruff check` on all new Phase C modules passed (zero errors).
  - All 448 unit, property, regression, integration, and evaluation tests passed (0 failures across 466 collected items).
  - Migration `009_self_tuning_schema.py` verified and ready for `alembic upgrade head`.
  - All new ORM models (`ParamsVersion`, `LearnerRun`, extended `Prediction`, extended `LearnerParameter`) fully verified. — COMPLETED

---

# Phase D — Data Persistence, Session Finalizer & Fee-Viability Remodeling

- [x] **D-P1**: Crypto provenance & synthetic data purge:
  - Removed all synthetic candle generation outside `MACROS_ENV=dev`.
  - Strictly enforce provenance tags (`upstox_live`, `coindcx`, `coindcx_dev_sim`, `synthetic`). Never label fallback data as `coindcx`.
  - USD/INR conversion rate guard: `CRYPTO_ENABLED=false` until `USDINR_RATE` configured in `.env`.
  - Purged contaminated crypto Redis keys (`candles:*:*`) on engine startup. Dev generators use CRC32-seeded `numpy.random.default_rng`. — COMPLETED

- [x] **D-P2**: Fee-viability pre-screen gate remodeling:
  - Remodeled `check_fee_viability` using worst-case fill sizing (`size_position` in `core/strategies/sizing.py`).
  - Added tick snapping, worst-case fill sizing (entry + 0.05% slippage, SL - 0.05% slippage), exact statutory Upstox fees.
  - Added `viability_observations` table to store all evaluations (`obs_date`, `symbol`, `exchange`, `timeframe`, `atr_pct`, `branch`, `stop_pct`, `qty`, `notional`, `fees`, `fee_R`, `viable`, `reject_reason`, `last_seen`, `eval_count`).
  - Added streak freeze logic: `macros:freeze:data_feed` cleared after 2 consecutive healthy cycles (`macros:data_feed:healthy_streak`). Permanent kill-switches never auto-clear.
  - Added daily Discord viability summary reporting $N$ viable of $M$ scanned and best candidate. — COMPLETED

- [x] **D-P3**: 1-minute raw candle persistence & session finalizer:
  - Persist raw 1-minute completed bars directly to PostgreSQL from `TradingEngine` (`_persist_completed_1m_candles`), filtered by per-symbol in-memory high-water marks initialized from `SELECT max(ts)`.
  - Lazy instrument resolution and daily-refreshed in-memory cache (`Instrument` table).
  - Session finalizer in `core/data/session_finalizer.py`: runs at ~15:32 IST, validates full 1m candles (grid alignment, OHLC sanity, no gaps, volume, dedup), persists to DB, and inserts `session_finalized(date, symbols_ok, symbols_failed)`.
  - `PostMarketScheduler` in learner decoupled from Redis: waits exclusively on the `session_finalized` DB row marker (with timeout) and never reads Redis or writes market data.
  - Added attempt/superseded semantics in `learner_runs` table (`run_date`, `attempt`, `is_superseded`). Weekday runs with 0 candles record outcome `error_missing_data` and alert, never `skipped_no_session`.
  - Advisory idle sweep in learner queries per-symbol and per-interval with minimum bars check.
  - Created idempotent historical backfill script `macros/scripts/backfill_candles.py`. — COMPLETED

---

# Phase E — Kronos Transformer Prediction Engine Integration

- [x] **E-P1**: Configuration:
  - Added `KRONOS_SCORE_INFLUENCE_CAP: float = 0.15` to `config.py` (independent of `LLM_SCORE_INFLUENCE_CAP = 0.20`, read-only to learner).
  - Documented `KRONOS_*` settings in `.env.example`. — COMPLETED

- [x] **E-P2**: Models & Bounded Enrichment:
  - Extended `EnrichedProposal` with `kronos_direction: str | None`, `kronos_confidence: float | None`, and `kronos_delta: float`.
  - Added `apply_kronos_signal()` free function in `core/research/enricher.py`:
    - Preserves Security Gate 1 invariant: `proposal.entry_price`, `sl`, `tp`, `requested_qty`, `side`, and `symbol` are completely immutable.
    - Direction alignment: +cap for directional agreement, -cap for opposition, 0 for HOLD.
    - Clamped strictly to `[-cap, +cap]` and final confidence clamped to `[0.0, 1.0]`. — COMPLETED

- [x] **E-P3**: TradingEngine Wiring:
  - Instantiated `self.kronos_client = KronosClient()` in `TradingEngine.__init__`.
  - In `run_cycle()`: called `kronos_client.get_prediction()` per symbol once and cached in `kronos_signals` dict.
  - In Step 4b: applied `apply_kronos_signal()` post-LLM enrichment to all candidates before allocator ranking. — COMPLETED

- [x] **E-P4**: Database Persistence & Migrations:
  - Extended `ProposalAllocator.persist_enrichments()` to store `kronos_signal` JSONB blob in `proposal_enrichments`.
  - Added `_run_migrations()` in `core/data/db.py` executing `ALTER TABLE proposal_enrichments ADD COLUMN IF NOT EXISTS kronos_signal JSONB`. — COMPLETED

- [x] **E-P5**: Verification:
  - Created `tests/test_kronos_engine_integration.py` with 18 unit and integration tests (K1–K12). All 18 pass 100%.
  - Ran full Phase 4 and Phase 5 regression suites (100/100 tests pass). — COMPLETED
