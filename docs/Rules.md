# Rules — Macros (boundaries for the AI coding tool)

> Mode: Design-stage. Read `Architecture.md`, `Phases.md`, `Memory.md` and `brain/security/security-checklist.md` before any change.

## Contents
- Stack rules
- Code rules
- Trading-safety rules (always on)
- Error handling
- Security rules (always on)
- Do / Don't for the AI
- Audit mode rule

## Stack rules
- Python 3.12, asyncio, pydantic v2, SQLAlchemy 2 + psycopg 3, Alembic migrations, httpx, tenacity, pandas/numpy, FastAPI + Jinja, redis-py, pyotp, selenium (login container only).
- Pin every dependency to an exact version in a lock file. Ask before adding any package.
- Avoid: unofficial exchange wrappers in the order path (write a thin signed client instead), `eval`/`exec` on any text from an LLM, web scraping libraries that execute JS (except the login container), CDN scripts in the dashboard.
- Indicators are own pure functions with unit tests; no hidden global state.

## Code rules
- One agent = one module with a typed input/output (pydantic models). Agents never call each other directly; they exchange records through Postgres/Redis streams.
- Strategy plugin interface (`strategies/<name>.py`): `class Strategy: name; version; params_schema; def propose(ctx) -> list[Proposal]`. No network, no file or DB access from a strategy; it only sees the context object.
- Type hints everywhere; `ruff` + `mypy` clean; no dead code, no commented-out blocks.
- Tests per change: unit tests for pure functions, property tests for fee/sizing math, replay tests on stored candles, and a test that a rejected proposal never reaches execution.
- Every function that moves money (sizing, fees, PnL) has tests with hand-computed expected values.
- All timestamps stored UTC; schedules in IST; use one clock helper so tests can freeze time.

## Trading-safety rules (always on)
1. `MACROS_ENV` defaults to `paper`. Never add a code path that places a live order outside `exec/` and never enable it in v1.
2. **Only `risk-guard` can create a valid order signature.** `macros-core` must not import `risk_guard.signer` or read the signing key.
3. An LLM output never sets quantity, price, SL, TP, or an order. LLM output is JSON validated against a schema and may only move a score within `LLM_SCORE_INFLUENCE_CAP`.
4. The learner writes only to `learned_params` / `param_changes`, and only inside `PARAM_BOUNDS`. It must never write `.env`, `config.py`, hard caps, or the signing key. A test must fail the build if any learner code path references those.
5. Hard caps (`DAILY_LOSS_LIMIT_INR`, `EQUITY_FLOOR_INR`, `MAX_LEVERAGE`, `MAX_RISK_PER_TRADE_PCT`, etc.) are read-only constants at runtime.
6. Kill switch freezes **new entries**; position monitoring and exits keep running.
7. Prefer shrink over reject; never force a trade to hit a trade-count target.
8. Every decision (proposal, veto, shrink, reject reason, order, fill, learner change) is written to the audit tables before the action happens.
9. Paper results must use the same fee and slippage functions as the backtester.

## Error handling
- Error shape for the dashboard API: `{"error": "<code>", "message": "<short>"}`; no stack traces, SQL or paths to the client.
- Log with structured JSON; levels: DEBUG/INFO/WARN/ERROR; a failed external call logs host + status, never headers or bodies that may contain tokens.
- Data or LLM outage → degrade (skip that signal) and alert; broker/DB/Redis outage or stale data → freeze new entries and alert.

## Security rules (always on)
- Never hardcode or log secrets; secrets only via env / Docker secrets / Redis (token). Never commit `.env`; keep `.env.example` with names only.
- Parameterized queries only; validate all external input (candles, news text, LLM JSON, Discord commands, dashboard forms) at the boundary.
- Authorization check on every dashboard route by default (middleware that requires opt-out, with a test that lists all routes and asserts auth).
- Do not disable TLS verification, CSRF protection, or password step-up to "make it work".
- No `eval`/`exec`/shell with external or LLM-derived text. The Pine converter outputs a declarative rule set interpreted by the engine, never executable code.
- Postgres and Redis ports stay unpublished; dashboard binds to 127.0.0.1 only.
- Do not put keys, balances or open positions into LLM prompts.
- Consult `brain/security/security-checklist.md` before marking any phase done.

## Do / Don't for the AI
- Do ask before adding dependencies or changing hard-cap semantics.
- Do keep changes inside the current phase's scope; update `Memory.md` at the end of every session.
- Don't refactor unrelated files; don't touch `config.py` values; don't weaken a test to pass.
- Don't generate live-trading code before Phase L is explicitly opened by the owner.

## Audit mode rule
When asked to audit security: read-only. Report findings in the `brain/security` format; do not fix in the same pass.
