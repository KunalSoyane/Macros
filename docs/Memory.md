# Memory
> Update at the end of every session. Keep short. The AI coding tool must keep this file current.

## Current status
- Phase: **Kronos Prediction Engine Integration (COMPLETE) & Data Pipeline Hardening**
- Last completed: 
  1. **Phase 10 — Kronos Transformer Prediction Engine Integration (2026-11-06)**:
     - Config: Added `KRONOS_SCORE_INFLUENCE_CAP = 0.15` (independent of `LLM_SCORE_INFLUENCE_CAP = 0.20`, read-only to learner).
     - Models & Enrichment: Extended `EnrichedProposal` with `kronos_direction`, `kronos_confidence`, and `kronos_delta`. Implemented `apply_kronos_signal()` free function in `core/research/enricher.py` enforcing strict trade parameter immutability (Security Gate 1) and side-aligned delta application (+cap for agreement, -cap for opposition, 0 for HOLD).
     - Engine & Allocator: `KronosClient` initialized in `TradingEngine.__init__`. Signals retrieved once per symbol during `run_cycle()` in `macros-core`, applied post-LLM enrichment. JSONB `kronos_signal` column persisted to `proposal_enrichments` via `allocator.py` with idempotent DB migration.
     - Tests: 18 integration tests in `tests/test_kronos_engine_integration.py` passing 100%; 100/100 regression test suite green.
  2. **Data Pipeline & Persistence Overhaul (2026-11-05)**:
     - 1m raw candle persistence to PostgreSQL from `TradingEngine` (`_persist_completed_1m_candles`) gated by an in-memory high-water mark initialized via `SELECT max(ts)`.
     - Lazy instrument creation and daily-refreshed in-memory cache (`Instrument` table).
     - Session finalizer (`core/data/session_finalizer.py`): executes at ~15:32 IST, validates day's 1m bars (grid alignment, OHLC sanity, no gaps, volume, dedup), persists to DB, and commits `session_finalized` row.
     - `PostMarketScheduler` in learner decoupled from Redis: gates solely on `session_finalized` DB row.
     - Added attempt/superseded semantics in `learner_runs` table (`run_date`, `attempt`, `is_superseded`). Weekday runs with 0 candles record outcome `error_missing_data` and alert, never `skipped_no_session`.
     - Advisory idle sweep queries per symbol and per interval with minimum bar thresholds.
  3. **Fee-Viability Gate Remodeling (2026-11-04 to 2026-11-05)**:
     - Remodeled `check_fee_viability` using risk-capped cost model and shared sizing (`size_position`).
     - Tick snapping, worst-case fill sizing (entry + 0.05% slippage, SL - 0.05% slippage), exact statutory Upstox fees.
     - Persists all evaluations to `viability_observations` table (`obs_date`, `symbol`, `exchange`, `timeframe`, `atr_pct`, `branch`, `stop_pct`, `qty`, `notional`, `fees`, `fee_R`, `viable`, `reject_reason`, `last_seen`, `eval_count`).
     - Daily Discord viability summary reporting $N$ viable of $M$ scanned and best candidate.
     - Streak freeze: `macros:freeze:data_feed` cleared after 2 consecutive healthy cycles (`macros:data_feed:healthy_streak`). Permanent kill-switches never auto-clear.
  4. **Crypto Provenance & Isolation (2026-11-04)**:
     - Removed all synthetic candle generation outside `MACROS_ENV=dev`.
     - True provenance tagging (`upstox_live`, `coindcx`, `coindcx_dev_sim`, `synthetic`). Never label fallback data as `coindcx`.
     - USD/INR conversion rate guard: refuses crypto symbols when `USDINR_RATE` is not set; `CRYPTO_ENABLED=false` until configured.
     - Purged contaminated crypto Redis keys (`candles:*:*`) on engine startup. Dev generators use CRC32-seeded `numpy.random.default_rng`.

## Decisions made
- 2026-11-06 Kronos ML signal runs per-symbol, bounded by `KRONOS_SCORE_INFLUENCE_CAP` (0.15), applied post-LLM enrichment without mutating original Proposal trade parameters.
- 2026-11-05 Session finalizer writes `session_finalized(date, symbols_ok, symbols_failed)` row; `PostMarketScheduler` in `macros-learner` waits only on this marker and never reads Redis or writes market data.
- 2026-11-05 Raw 1-minute completed bars are persisted to PostgreSQL with per-symbol high-water marks; 5m/15m are derived via resampling.
- 2026-11-05 Fee-viability pre-screen gate uses shared worst-case fill sizing and persists all evaluations to `viability_observations`.
- 2026-11-04 `CRYPTO_ENABLED=false` enforced until `USDINR_RATE` is configured; crypto symbols refused when rate is missing. Synthetic data strictly forbidden in paper/live environments.
- 2026-10-29 Self-tuning learner runs post-market only (15:30/15:45 IST daily) inside `macros-core`/`macros-learner` until container shutdown; never during active market hours.
- 2026-10-29 Full funnel proposals (both selected and unselected shadow proposals) are logged to `predictions` to prevent survivorship and selection bias.
- 2026-10-29 State persistence guaranteed across restarts via PostgreSQL (`params_versions`, `learner_parameters`, `learner_history`, `learner_runs`).
- 2026-10-22 Name Macros; from-scratch rewrite of Kronos; paper only in v1
- 2026-10-22 Modular monolith + separate risk-guard; Postgres + Redis; Docker Compose; local-only dashboard; Discord for remote updates
- 2026-10-22 Daily loss ₹100 and equity floor ₹800 freeze new entries; exits keep running
- 2026-10-22 5 proposals → 2 selected per cycle; shrink before block; never force trades
- 2026-10-22 Sector re-evaluated every 30 min; cycle 5 min; monitor 30 s; no entries after 15:00; square-off 15:20
- 2026-10-22 Learner auto-applies bounded changes with rollback; cannot touch `.env`/`config.py`
- 2026-10-22 Free LLMs: Gemini primary, Groq/OpenRouter fallback; owner can add keys
- 2026-10-22 Multi-day (CNC) and crypto (CoinDCX paper, leverage 5) included in v1; Pine converter last/optional; Kronos model optional signal

## Conventions discovered
- 2026-10-22 Repo root is `macros/`; all services are sub-packages inside it
- 2026-10-22 `config.py` lives at `macros/config.py`; mounted read-only into containers via `config_vol`
- 2026-10-22 `Settings` is the pydantic-settings class; `settings` is the module-level singleton
- 2026-10-22 All secrets are `SecretStr`; `log_startup_config()` redacts them before any INFO log
- 2026-10-22 Live mode blocked by `model_validator` in `config.py` — no extra runtime gate needed
- 2026-10-22 Test suite uses `require_postgres` and `require_redis` fixtures in `conftest.py`; integration tests requiring live DB/Redis cleanly skip when running in local environments without Docker bridge connectivity
- 2026-10-22 `Decision` model uses `.verdict` (APPROVED/SHRUNK/REJECTED), not `.action`
- 2026-10-22 `calculate_intraday_fees()` takes `buy_turnover/sell_turnover` (price × qty), not price/qty separately
- 2026-10-22 `PaperEvaluationOrchestrator` must override `compliance.max_orders_per_sec = 10_000` — default 2/sec fires immediately in simulation
- 2026-10-22 Expensive pytest fixtures for simulation should use `scope="class"` to avoid re-running per test method

## Known issues / open bugs
- Phases 1, 2, 7, 8 integration tests skip/fail locally due to missing psycopg/Redis — expected; pass in Docker.

## Security notes
- All findings F-01…F-15 closed or accepted in writing; see `docs/Paper_Evaluation_Report.md` §5
- Security gate status: all Phases 0–12 security gates verified ✅
- Live mode remains blocked: `MACROS_ENV=paper` enforced via `model_validator` in `config.py`

## Environment notes
- Env var names required (no values): MACROS_ENV, DATABASE_URL, REDIS_URL, REDIS_PASSWORD, UPSTOX_API_KEY, UPSTOX_SECRET, UPSTOX_MOBILE, UPSTOX_PIN, UPSTOX_TOTP_SECRET, UPSTOX_WHITELISTED_IP, COINDCX_API_KEY, COINDCX_API_SECRET, DISCORD_WEBHOOK_URL, DISCORD_BOT_TOKEN, DISCORD_OWNER_ID, GEMINI_API_KEY, GROQ_API_KEY, OPENROUTER_API_KEY, DASHBOARD_PASSWORD_HASH, SESSION_SECRET, RISK_SIGNING_KEY
