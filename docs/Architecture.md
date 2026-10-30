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
| Optional model | Kronos-mini/small (HuggingFace) in Docker profile `kronos` | Optional signal; CPU/RAM heavy on 8 GB |
| Container | Docker Compose, profiles: `core`, `login`, `kronos` | Owner's usual workflow |

## System flow (one trading cycle)

![architecture](architecture.png)

1. Scheduler ticks (cycle 5 min; monitor 30 s; sector re-eval 30 min; learner after trades and nightly).
2. Data agent pulls candles, validates (staleness, gaps, outliers), resamples to 5 min, stores and caches.
3. Regime agent classifies the market; sector ranker picks the sector (bullish or bearish bias gives long/short side preference); screener takes top N symbols, drops unaffordable ones.
4. Research agent gathers news/notices from several sources and asks the LLM for bounded JSON scores; macro/events agent flags no-trade windows.
5. Strategy agents (momentum, mean reversion, breakout, plus plugins) emit **5 proposals** with entry, SL, TP, requested size.
6. Devil's-advocate (LLM, text only) lists objections; confidence is reduced by a bounded amount. Allocator ranks and keeps **2**.
7. `risk-guard` checks hard caps, shrinks size/tightens to fit, or rejects with a reason; on pass it signs the order (HMAC).
8. Execution agent verifies the signature and sends to PaperBroker (v1) — or a live broker connector (disabled in v1).
9. Position monitor (30 s) trails stops, applies TP/SL/time stops, intraday square-off at 15:20, no entries after 15:00.
10. Learner updates bounded parameters, rolls back on degradation, reports to Discord. Every step writes to the audit tables.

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
| candles | instrument_id, ts, o/h/l/c/v, interval, source |
| regime_snapshots, sector_scores | ts, label/score, inputs |
| research_items | source, url, hash, published_at, summary, sentiment, llm_model |
| strategies | name, version, params, enabled, weight |
| proposals | cycle_id, strategy, symbol, side, entry, sl, tp, requested_risk, confidence, reasoning |
| decisions | proposal_id, devils_advocate_notes, allocator_rank, risk_verdict, shrink_applied, reject_reason |
| orders, fills | idempotency key, signature check result, broker, fees breakdown, slippage |
| positions, trades | entry/exit, MFE/MAE, net PnL, strategy, params snapshot |
| equity_snapshots | ts, equity, daily_pnl, freeze state |
| learned_params, param_changes | versioned values, bounds checked, reason, rollback pointer |
| predictions | model/agent, symbol, horizon, predicted, realised (for calibration) |
| backtest_runs | strategy, range, costs model, metrics |
| app_logs, metrics, alerts, audit_log | Logs tab, health, Discord history, append-only audit |

Postgres roles: `core_rw`, `risk_rw` (owns `decisions`, `equity_snapshots`, freeze state), `exec_rw`, `dash_ro`. `audit_log` is insert-only for all app roles.

## Hard caps and config

All in `.env`/`config.py`; the learner has no write path to either. **stated** = owner gave it; **proposed** = needs confirmation.

| Key | Default | Source |
|---|---|---|
| MACROS_ENV | paper (dev/paper/live) | stated |
| START_CAPITAL_INR | 1000 | stated |
| DAILY_LOSS_LIMIT_INR | 100 | stated |
| EQUITY_FLOOR_INR | 800 | stated |
| MAX_LEVERAGE | 5 | stated |
| PROPOSALS_PER_CYCLE / SELECTED_PER_CYCLE | 5 / 2 | stated |
| CYCLE_SECONDS / MONITOR_SECONDS / SECTOR_REEVAL_MIN | 300 / 30 / 30 | stated |
| ENTRY_CUTOFF / INTRADAY_SQUAREOFF (IST) | 15:00 / 15:20 | stated |
| SCAN_TOP_N | 10 | proposed |
| MAX_RISK_PER_TRADE_PCT | 2.0 | proposed |
| MAX_OPEN_POSITIONS | 3 | proposed |
| SECTOR_RISK_BUDGET_PCT | 3.0 | proposed |
| MAX_ORDERS_PER_SEC | 2 | proposed (exchange threshold cited in sources is 10) |
| LLM_SCORE_INFLUENCE_CAP | 0.20 | proposed |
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
