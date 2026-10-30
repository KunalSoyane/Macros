# Memory
> Update at the end of every session. Keep short. The AI coding tool must keep this file current.

## Current status
- Phase: **Continuous Self-Tuning & Memory Architecture (Phase C COMPLETE)** → Full implementation of all 7 pillars and 7-step roadmap.
- Last completed: Phase C verification — **448 passed, 18 skipped, 0 failed** across all 466 tests. Key implementations:
  1. `config.py`: Added 7 parameters (`ROLLBACK_WINDOW_TRADES=40`, `ROLLBACK_ABS_TOLERANCE_R=0.35`, `PARAM_DRIFT_CAP_PCT=0.30`, `LEARNER_COOLDOWN_DAYS=5`, `MAX_TRADES_PER_DAY=6`, `SHADOW_WEIGHT=0.5`, `PARAM_CONSTRAINTS`).
  2. `migrations/versions/20261029_09_009_self_tuning_schema.py`: Tables `params_versions`, `learner_runs`, added 5 columns to `predictions`, and `extra_data` to `learner_parameters`.
  3. `core/learner/constraints.py`: Cross-parameter relational constraint evaluator before parameter writes.
  4. `core/learner/shadow_resolver.py`: Next-candle Open ± 0.05% slippage entry, intra-candle SL-first resolution, Brier error fault tagging.
  5. `core/learner/idle_backtester.py`: Stationary 5-day block-bootstrap (200 replications) preserving autocorrelation.
  6. `core/learner/rollback.py`: `DualGateRollback` (`ΔR < -0.35R` AND `LCB_95%(ΔR) < 0` over 40-trade window).
  7. `core/learner/bandit.py`: Empirical-Bayes hyper-prior pooling across `(strategy, regime, volatility)` triplets + DB state persistence.
  8. `core/learner/optimizer.py`: `GridOptimizer` with 12/16-pair discrete grid and One-Change-Per-Run rule.
  9. `core/strategies/runner.py`: Full funnel proposal logging (selected + shadow) with `cost_r` and `breakeven_p`.
  10. `core/learner/orchestrator.py` & `scheduler.py`: Daily post-market execution at 15:30 IST wired into `core/main.py`.

## Decisions made
- 2026-10-29 Self-tuning learner runs post-market only (15:30 IST daily) inside `macros-core` until container shutdown; never during active market hours.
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
