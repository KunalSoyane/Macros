# Architecture — Macros

> Mode: Design-stage. Everything is planned; nothing is implemented. Security details: `brain/security/`.

## Contents
- Stack decisions
- System flow
- Services and agents
- Repo structure (planned)
- Data model
- Hard caps and config
- Fee model
- Auth design
- API and internal conventions
- Environments and deployment
- Third-party services

## Stack decisions

| Layer | Choice | Why |
|---|---|---|
| Shape | Modular monolith (`macros-core`) + separate `risk-guard` + `dashboard` + `upstox-login` | Solo builder: one codebase, few moving parts. `risk-guard` is separate so strategy/LLM code cannot reach it or its signing key |
| Language | Python 3.12, asyncio | Owner's primary language; best data/quant ecosystem |
| DB | PostgreSQL 16 | Relational audit trail + learning state; time-series volume is small (5-min bars) so no Timescale needed |
| Cache/flags | Redis 7 (password, internal network) | Latest prices, locks, rate limits, kill flag, Upstox token with EOD TTL |
| Data libs | pandas, numpy; own indicator functions (pin versions) | Fewer third-party packages in the supply chain |
| HTTP | httpx + tenacity (retry with backoff) | Timeouts and retries on every external call |
| Config | pydantic-settings reading `.env`; `config.py` for caps and bounds, mounted read-only in containers | Owner edits values; the learner cannot write them |
| LLM | Provider router: Google Gemini (AI Studio free tier) primary, Groq and OpenRouter `:free` models as fallbacks; owner can add other keys | Free-tier lists in Oct 2026 rank Gemini as the strongest free model; limits change often so the router reads limits and handles 429 at runtime |
| Dashboard | FastAPI + Jinja server-rendered pages + small local JS (charts bundled, no CDN), bound to 127.0.0.1 | No phone access wanted; smallest attack surface |
| Alerts/commands | Discord webhook (alerts) + bot (owner-only commands) | Owner's choice |
| Backtest | Own event-driven engine, same fee/slippage model as paper broker | One cost model everywhere |
| ML Signal Model | Kronos transformer (`NeoQuasar/Kronos-mini` via HuggingFace) | Directional advisory signal integrated in `macros-core`; runs in-process or via `kronos` microservice container |
| Container | Docker Compose, profiles: `core`, `login`, `kronos` | Owner's usual workflow |

## System flow (one trading cycle)

![architecture](architecture.png)

1. **Scheduler tick:** Cycle ticks every 5 min; position monitor every 30 s; sector re-evaluation every 30 min; session finalizer at ~15:32 IST; learner post-market at 15:45 IST.
2. **Data ingestion & persistence:** Candles pulled from Upstox (NSE/BSE) or CoinDCX (crypto). Real raw completed 1-minute bars are persisted to PostgreSQL (`candles` table) with per-symbol high-water mark filters, resampled to 5m/15m, and published to Redis (`candles:{tf}:{sym}`). Data feed failure ratio $\ge 50\%$ sets a temporary freeze (`macros:freeze:data_feed`), auto-clearing after 2 consecutive healthy cycles.
3. **Fee-viability pre-screen gate:** Screened symbols pass `check_fee_viability()` before strategy execution. Applies risk-capped cost model with tick-snapping, worst-case fill sizing (entry $+ 0.05\%$ slippage, SL $- 0.05\%$ slippage), and exact statutory charges. Evaluations are recorded in `viability_observations`.
4. **Regime & sector selection:** Market regime is classified (trending, ranging, high volatility, risk-off); sector ranker picks focus sector; screener takes top N liquid symbols.
5. **Strategy generation:** Built-in self-tuning strategies (ORB, VWAP Pullback, Gap-and-Go, Sector RS, Squeeze Breakout, Mean Reversion, Donchian Breakout) emit trade proposals with entry, SL, TP, and requested sizing inside hard caps.
6. **Research enrichment & Kronos signal:**
   - Multi-source RSS feeds/news evaluated by LLM router (Gemini, Groq, OpenRouter) into bounded sentiment scores ($\pm \text{LLM\_SCORE\_INFLUENCE\_CAP} = 0.20$); devil's advocate applies critiques; macro calendar flags no-trade event windows.
   - Per-symbol Kronos directional prediction retrieved via `KronosClient`. Bounded delta ($\pm \text{KRONOS\_SCORE\_INFLUENCE\_CAP} = 0.15$) applied via `apply_kronos_signal()` post-LLM enrichment. Direction-aligned (+cap for agreement, -cap for opposition, 0 for HOLD). Proposal trade parameters (price, SL, TP, qty) remain strictly immutable (Security Gate 1).
7. **Allocator selection:** Candidate proposals ranked by `adjusted_confidence` descending. Top 2 non-blackout proposals with positive edge over friction are selected. Enrichments (including `kronos_signal` JSONB) and decisions persisted to DB.
8. **Risk-guard vetting:** Isolated `risk-guard` container verifies hard caps (daily loss, equity floor, single-trade risk, sector budget, leverage). Shrinks size before blocking; signs approved orders with HMAC-SHA256.
9. **Execution & monitoring:** Execution service verifies HMAC signature and submits orders to PaperBroker. Position monitor (30 s) manages trailing stops, SL/TP exits, 15:00 entry cutoff, and 15:20 intraday square-off.
10. **Session finalizer & Learner update:**
    - At ~15:32 IST, the data service session finalizer audits the day's full 1m series, validates continuity and OHLC sanity, and writes a `session_finalized` DB marker.
    - Post-market scheduler in `macros-learner` (15:45 IST) triggers solely on the `session_finalized` marker. Resolves shadow proposals, updates empirical-Bayes bandit, runs grid optimizer, evaluates dual-gate rollback, and commits/reverts versioned parameters.

Policy "never reject everything silently": risk-guard prefers shrink over block; if nothing passes, the dashboard and Discord say exactly why. It does **not** force a trade.

## Services and agents

| Component | Process | Responsibility |
|---|---|---|
| scheduler, data, regime, sector, screener, research, macro, technical, fundamental, strategies, devil's advocate, allocator, learner, backtester, performance | `macros-core` | Everything that produces proposals or learning; no broker credentials, no signing key |
| risk-guard | own container | Hard caps, kill switch, daily loss, equity floor, signer; reads caps from read-only `config.py`; no LLM, no network except Postgres/Redis |
| execution + position monitor + broker connectors | `macros-exec` (or a module in `risk-guard` network segment) | Verifies signature, places orders (paper in v1), reconciles state, holds broker credentials |
| compliance | module called by risk-guard | Order-rate cap, lot/tick, circuit band, surveillance-list skip, no short in delivery |
| monitoring/kill-switch watchdog | module in risk-guard | Data-feed staleness, API error rate, IP mismatch, DB/Redis health → freeze entries |
| upstox-login | on-demand container | Headless Chrome + TOTP login, writes the day's token to Redis (EOD TTL) |
| dashboard | own container | Read-only DB role; pause/panic via risk-guard API; password login |

## Repo structure (planned)

```
macros/
  docker-compose.yml  .env.example  config.py  pyproject.toml
  core/        scheduler.py  data/  agents/  strategies/  allocator.py  learner/  backtest/  llm/
  risk_guard/  guard.py  caps.py  signer.py  killswitch.py  compliance.py
  exec/        paper_broker.py  upstox.py  coindcx.py  monitor.py  fees.py
  dashboard/   app.py  routes/  templates/  static/
  login/       upstox_login.py  Dockerfile
  migrations/  tests/  docs/  brain/security/
```

## Data model (Postgres)

| Table | Key columns / purpose |
|---|---|
| instruments | symbol, exchange (NSE/BSE/COINDCX), segment, sector, lot/tick size, flags |
| candles | instrument_id, ts, o/h/l/c/v, interval, source (raw 1m and resampled bars) |
| session_finalized | date (PK), symbols_ok, symbols_failed, finalized_at (gating marker for learner) |
| viability_observations | obs_date, symbol, exchange, timeframe, atr_pct, branch, stop_pct, qty, notional, fees, fee_R, viable, reject_reason, last_seen, eval_count |
| regime_snapshots, sector_scores | ts, label/score, inputs |
| research_items | source, url, hash, published_at, summary, sentiment, llm_model |
| strategies | name, version, params, enabled, weight |
| proposals | cycle_id, strategy, symbol, side, entry, sl, tp, requested_risk, confidence, reasoning |
| proposal_enrichments | proposal_id, cycle_id, symbol, sentiment_score, adjusted_confidence, objections, kronos_signal (JSONB), ts |
| decisions | proposal_id, devils_advocate_notes, allocator_rank, risk_verdict, shrink_applied, reject_reason |
| orders, fills | idempotency key, signature check result, broker, fees breakdown, slippage |
| positions, trades | entry/exit, MFE/MAE, net PnL, strategy, params snapshot |
| equity_snapshots | ts, equity, daily_pnl, freeze state |
| params_versions, learner_parameters, learner_history | versioned values, bounds checked, reason, rollback pointer |
| learner_runs | run_date, attempt, outcome, is_superseded, changes_count, rollback_triggered, metrics |
| predictions | model/agent, symbol, horizon, predicted, realised, is_shadow, cost_r, breakeven_p, params_version, is_fault |
| backtest_runs | strategy, range, costs model, metrics |
| app_logs, metrics, alerts, audit_log | Logs tab, health, Discord history, append-only audit |

Postgres roles: `core_rw`, `risk_rw` (owns `decisions`, `equity_snapshots`, freeze state), `exec_rw`, `dash_ro`. `audit_log` is insert-only for all app roles.

## Hard caps and config

All in `.env`/`config.py`; the learner has no write path to either. **stated** = owner gave it; **proposed** = needs confirmation.

| Key | Default | Source |
|---|---|---|
| MACROS_ENV | paper (dev/paper/live) | stated |
| START_CAPITAL_INR | 10000.0 | stated |
| DAILY_LOSS_LIMIT_INR | 1000.0 | stated |
| EQUITY_FLOOR_INR | 8000.0 | stated |
| MAX_LEVERAGE | 5.0 | stated |
| PROPOSALS_PER_CYCLE / SELECTED_PER_CYCLE | 5 / 2 | stated |
| CYCLE_SECONDS / MONITOR_SECONDS / SECTOR_REEVAL_MIN | 300 / 30 / 30 | stated |
| ENTRY_CUTOFF / INTRADAY_SQUAREOFF (IST) | 15:00 / 15:20 | stated |
| SCAN_TOP_N | 10 | proposed |
| MAX_RISK_PER_TRADE_PCT | 2.0 | proposed |
| MAX_OPEN_POSITIONS | 3 | proposed |
| SECTOR_RISK_BUDGET_PCT | 3.0 | proposed |
| MAX_ORDERS_PER_SEC | 2 | proposed (exchange threshold cited in sources is 10) |
| LLM_SCORE_INFLUENCE_CAP | 0.20 | proposed |
| KRONOS_SCORE_INFLUENCE_CAP | 0.15 | proposed |
| MAX_COST_R | 0.25 | proposed |
| DATA_FEED_FAIL_RATIO | 0.50 | proposed |
| DATA_FEED_HEALTHY_CYCLES_TO_CLEAR | 2 | proposed |
| LEARN_MIN_TRADES / ROLLBACK_TOLERANCE | 30 / configurable | proposed |
| PARAM_BOUNDS | min/max for every learnable parameter | proposed, owner edits |

## Fee model (Upstox, from the owner's calculator link)

Per Upstox's page: intraday brokerage is the lower of ₹20 or 0.1% per executed order (both legs); intraday STT 0.025% on sell; exchange (NSE equity) about 0.00345%; SEBI ₹10 per crore; GST 18% on brokerage + exchange + SEBI; intraday stamp duty 0.003% on buy. Delivery: ₹20 per order, STT 0.1% on buy and sell, stamp 0.015% on buy. These rates are config values; the page's widget shows slightly higher STT than its text, so calibrate against real contract notes.

Worked example, intraday, ₹5,000 per leg: brokerage 2 × 5.00 = 10.00; STT 1.25; exchange 0.345; SEBI 0.01; GST 1.864; stamp 0.15; total ≈ ₹13.62 (0.272% of leg value; 1.36% of ₹1000 capital). The same function is used by PaperBroker, the backtester and the `edge_below_cost` check.

## Auth design (summary)

- Dashboard: single owner, password (argon2id hash in env), server-side session in Redis (12 h), `HttpOnly; SameSite=Strict` cookie, CSRF token on every POST, login throttling and lockout, bound to 127.0.0.1. Pause/panic/resume/kill-reset require password re-entry (step-up).
- Discord commands: only the owner's user ID in one private channel. Discord may **pause** and **panic** (safe direction); **resume, kill-reset and any live arming happen only on the dashboard**.
- Service-to-service: private Docker network, Redis password, per-role Postgres credentials, orders carry an HMAC signature from `risk-guard` verified by `macros-exec`; `macros-core` never holds the key.
- Broker: Upstox OAuth + TOTP (SEBI framework requires OAuth and 2FA); token in Redis with EOD TTL, never in files or logs; static IP guard compares current public IP to the whitelisted one.

## API and internal conventions
- Dashboard routes: `GET /api/...` read-only JSON; `POST /api/control/*` need CSRF + step-up; all errors `{"error": code, "message": short}` with no stack traces.
- Internal events: Redis streams with idempotency keys (`cycle_id:symbol:strategy`); consumers are idempotent; poison messages go to a dead-letter stream.
- Time: store UTC, schedule in IST; every DB row has `created_at`.
- All external calls: timeout, retry with jitter, circuit breaker; 429 handled explicitly.

## Environments and deployment
- `dev`: fake data + PaperBroker; `paper`: live market data + PaperBroker (**v1 target**); `live`: requires `LIVE_ARMED=true`, a completed Phase L checklist and dashboard arming — **not implemented in v1**.
- Docker Compose on the laptop; Postgres/Redis ports are not published to the host. Config volume read-only. Nightly `pg_dump` to a local volume; restore tested in S4.
- Later move to a VPS: static IP then removes the weekly manual IP update.

## Third-party services
Upstox (data, orders, OAuth), CoinDCX (public market data; trading API with key+secret and optional IP binding), news sources (candidates: Google News RSS, Economic Times/Moneycontrol RSS, exchange announcements — verified in Phase 5), Gemini/Groq/OpenRouter free tiers, Discord, HuggingFace (optional Kronos weights). Data sent to free LLMs may be retained by the provider: never send keys, balances or positions.
