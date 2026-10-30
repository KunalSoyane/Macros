# PRD — Macros

> Mode: Design-stage. Nothing here is built yet. Items marked **(stated)** came from the owner; **(proposed)** are design defaults the owner must confirm; `TBD` means unanswered.

## Contents
- Problem & goals
- User
- Features (MUST / SHOULD / COULD)
- User stories and acceptance criteria
- Out of scope (v1)
- Success metrics
- Constraints
- Open questions

## Problem & goals

Kronos (v4.3) is a single-model NSE intraday bot with fixed per-symbol thresholds and fixed SL/TP tiers in `config.py`. **Macros** replaces it from scratch with a multi-agent system that, by itself and from data it gathers, decides: which sector and symbols to look at today, which strategy fits the market regime, how much to risk, and where to place TP/SL — then monitors and learns from every trade.

Goals (stated):
1. Cover NSE/BSE equity (intraday + multi-day) and crypto (CoinDCX), long and short where allowed.
2. Paper trading first (v1). Live code paths exist only behind a gate and stay disabled in v1.
3. Hard safety limits live in `.env` / `config.py` and can never be changed by the bot or its learner.
4. Self-learning: auto-applies bounded changes to strategy weights, confidence thresholds, sizing and TP/SL parameters, and reports each change to the owner.
5. Versatile backtesting: add a strategy as a Python plugin (and later via a Pine Script converter) and backtest it against fee-aware history.
6. Runs as Docker containers on the owner's Windows laptop, later on a server. Updates arrive on Discord.

## User

One user: the owner (solo builder, IT engineering student, Python-primary). No other users, no multi-tenancy.

## Features

### MUST (v1)
- Market data agent: Upstox candles (NSE/BSE, ~1 month history), CoinDCX public candles; validate, normalise to 5-minute bars, store in Postgres, cache in Redis.
- Regime + sector agent: classify market (trending / ranging / high-vol / risk-off), rank sectors, pick one sector, re-evaluate every 30 minutes **(stated)**.
- Screener: from the chosen sector scan the top N symbols **(N = 10 proposed; owner said "5 or 10")**, drop anything unaffordable for the account's buying power.
- Research agent: multi-source online search (news, exchange notices, VIX/breadth proxies) summarised by a free LLM into bounded scores.
- Strategy agents (plugin interface) producing **5 proposals per cycle**; devil's-advocate review; allocator selects **2** **(stated)**. No forced execution.
- Bot-decided risk per trade, position size, TP and SL (volatility/regime based, learned multipliers), inside hard caps.
- `risk-guard`: independent, deterministic, no LLM. Shrinks before it blocks; only it can sign orders. Kill switch: daily loss ₹100 (10% of ₹1000) and equity floor ₹800 freeze new entries, open positions keep being managed **(stated)**.
- Paper broker with full Upstox fee model and slippage; ledger; position monitor every 30 s **(stated: 30–60 s)**; no entries after 15:00, intraday square-off 15:20 **(stated)**.
- Multi-day (CNC delivery) paper trades in v1 **(stated)**: long only, no leverage.
- Crypto paper trading (CoinDCX), leverage default 5 **(stated)**, runs whenever the container runs **(stated)**.
- Discord: alerts + owner-only commands. Dashboard: local web UI with page dropdown (live status, today's plan, positions, PnL, trade history, AI analytics, risk matrix, health check, broker audit, strategies/backtests, learning changes) and a **separate Logs tab** **(stated)**.
- Learner: bounded self-tuning + automatic rollback + Discord report.
- Backtester: walk-forward, fee-aware, Python strategy plugins.

### SHOULD
- Kronos transformer (NeoQuasar Kronos-mini/small via HuggingFace) as **one optional prediction signal**, called only for prediction **(stated)**.
- Compliance agent: SEBI personal-use limits (order rate), lot/tick sizes, circuit bands, surveillance-list skip.
- Performance analyst: attribution per strategy, decay detection.

### COULD
- Pine Script converter producing a declarative rule set (not executable code) **(stated: last, optional)**.
- Live arming flow for Upstox/CoinDCX (deferred; not in v1).

## User stories and acceptance criteria

| ID | Story | Acceptance criteria |
|---|---|---|
| US-1 | As the owner I want a daily plan I can read | Dashboard "Today's plan" shows sector, scanned symbols, 5 proposals, 2 selected, and for every rejected item the exact reason, refreshed each cycle |
| US-2 | I want the bot to size and place TP/SL itself | Every trade row stores risk %, size, SL, TP, and the inputs that produced them; none exceed hard caps (test: 100% of trades within caps in a 2-week paper run) |
| US-3 | I want it to stop losing more than my limits | Injecting a ₹100 daily loss flips the freeze flag within one monitor tick; new entries are refused; existing positions still exit by SL/TP/EOD |
| US-4 | I want the learner to improve but not run wild | Every parameter change is within `PARAM_BOUNDS`, logged with before/after, reported on Discord, and auto-reverted when rolling expectancy degrades by more than the configured tolerance |
| US-5 | I want to test new strategies | Dropping a new `strategies/<name>.py` implementing the interface makes it appear in the backtest list without core changes |
| US-6 | I want to see what it is doing without logs noise | Logs are only visible on the Logs tab; other pages never render raw logs |
| US-7 | I want realistic paper results | Paper fills include brokerage, STT, exchange, SEBI, GST, stamp duty and slippage; a trade whose expected edge is below its cost is rejected with reason `edge_below_cost` |
| US-8 | I want to stay informed on Discord | Alerts: trade opened/closed, freeze triggered, IP mismatch, data/LLM outage, daily report, learner change |

## Out of scope (v1)
- Live order placement on any broker.
- Phone/remote dashboard access (owner decided Discord only).
- Options/futures strategies on NSE; margin lending; tax reporting.
- Paid data feeds or paid LLMs.
- Multi-user, multi-tenant, public hosting.

## Success metrics (measured, not promised)

The owner expects ~20% profit in one week **(stated)**. Nothing in this design can guarantee that: compounding 20% weekly would be 1.2^52 ≈ 13,100x per year, and fees at ₹1000 capital are large (see Architecture.md, Fee model). Macros therefore **reports** these after each paper run: net P&L after all charges, win rate, expectancy per trade, max drawdown vs the ₹100/₹800 limits, trades/day, proposals vs rejections by reason, LLM/data uptime, learner changes and rollbacks.

## Constraints
- Solo build; no deadline pressure, tasks are small (see Phases.md).
- Windows 11 Home, 8 GB RAM, Docker Desktop/WSL2: memory is tight (Postgres + Redis + 2 Python services + optional PyTorch). Kronos model is an optional profile.
- Free data and free LLMs only; free-tier limits change often.
- SEBI retail-algo framework: Upstox orders must come from a registered static IP; owner uses 1 of 2 IP slots and updates it manually (changes allowed about once a week). Personal use below the exchange order-rate threshold needs no strategy registration.
- Hard caps and secrets never modified by learning.

## Open questions (assumptions to confirm — all `proposed`)
1. Per-trade risk cap (proposed 2% of equity), max open positions (proposed 3), correlated same-sector risk budget (proposed 3% of equity).
2. Crypto: separate wallet or shared INR equity? USDT↔INR conversion source? Do daily loss/floor apply to combined equity? (TBD)
3. Scan size N (5 vs 10): proposed 10, config.
4. Cycle semantics at 15:00–15:20: monitoring only, no entries.
5. Timezone: all schedules in IST; crypto uses UTC timestamps internally.
6. Exact free news sources (see Architecture.md candidate list; confirmed in Phase 5).
