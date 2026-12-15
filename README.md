<div align="center">

<!-- TODO: Add project logo SVG/PNG here -->
<p align="center">
  <code>[ MACROS TRADING SYSTEM ]</code>
</p>

# Macros

**Agents that trade. A risk-guard they can't talk to.**

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/)
[![Docker](https://img.shields.io/badge/docker-compose-2496ED.svg)](https://www.docker.com/)
[![PostgreSQL](https://img.shields.io/badge/postgres-16-336791.svg)](https://www.postgresql.org/)
[![Redis](https://img.shields.io/badge/redis-7-DC382D.svg)](https://redis.io/)
[![Status](https://img.shields.io/badge/status-design--stage-orange.svg)](#-roadmap)
[![Mode](https://img.shields.io/badge/mode-paper--trading-yellow.svg)](#-safety-first)
<!-- TODO: Confirm and apply official project license before v1.0 release -->
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[Documentation](docs/PRD.md) &nbsp;•&nbsp; [Roadmap](#-roadmap) &nbsp;•&nbsp; [Architecture](docs/Architecture.md)

</div>

---

## Table of Contents
- [Disclaimer](#-disclaimer)
- [Why Macros?](#-why-macros)
- [How a Cycle Works](#-how-a-cycle-works)
- [Architecture](#-architecture)
- [Safety First](#-safety-first)
- [Features by Layer](#-features-by-layer)
- [Dashboard Preview](#-dashboard-preview)
- [Fee-Aware by Design](#-fee-aware-by-design)
- [Strategy Plugin Example](#-strategy-plugin-example)
- [Quick Start](#-quick-start)
- [Roadmap](#-roadmap)
- [Tech Stack](#-tech-stack)
- [Contributing](#-contributing)
- [Security](#-security)
- [Acknowledgements](#-acknowledgements)
- [License](#-license)

---

## ⚠️ Disclaimer

> [!WARNING]
> **Not financial advice. For research and paper-trading evaluation only.**
> Algorithmic trading involves substantial risk of financial loss. Macros is an experimental, multi-agent trading system operating in paper-trading mode. Live order routing is deliberately disabled in v1. No past backtest, simulation, or paper-trading performance guarantees future results or profitability. Never allocate capital you cannot afford to lose completely.

---

## 💡 Why Macros?

* **AI sizes and plans, but inside immutable guardrails:** Strategy agents compute their own entry, stop-loss (SL), take-profit (TP), and position sizing from real volatility (ATR), but an independent, deterministic risk-guard enforces rigid capital limits the AI cannot relax or override.
* **LLMs contextualize news; code executes the math:** Free-tier Large Language Models (Gemini, Groq, OpenRouter) parse announcements and financial news to gauge sentiment, but core indicators, position math, and risk checks are strictly evaluated in deterministic Python.
* **Bounded self-learning with automated rollback:** The system tunes its strategy weights, sizing multipliers, and thresholds based on realized trade outcomes. Any shift is clamped to pre-configured bounds and automatically reverted if rolling expectancy degrades.
* **Paper-first with realistic Indian market fees:** Simulated fills account for brokerage, STT, exchange turnover fees, SEBI charges, GST, stamp duty, and slippage. Proposals where expected edge is smaller than transaction costs are discarded immediately.
* **Extensible plugin architecture:** New strategies are implemented as modular, sandboxed Python plugins or imported via a declarative Pine Script parser without touching engine internals.

---

## 🔄 How a Cycle Works

Every 5 minutes during trading hours, Macros runs an autonomous end-to-end evaluation cycle:

1. **Scheduler tick:** The 5-minute cycle triggers in `macros-core`; position monitor runs every 30 seconds in `macros-exec`; sector evaluation runs every 30 minutes; session finalizer runs at ~15:32 IST; learner post-market cycle runs at 15:45 IST in `macros-learner`.
2. **Data ingestion & raw persistence:** Real 1-minute completed candles are pulled from Upstox (NSE/BSE) or CoinDCX (crypto), validated, and persisted directly to PostgreSQL (`candles` table) with per-symbol in-memory high-water marks. Bars are resampled to 5-minute (or 15-minute) intervals and published to Redis. Data feed failures $\ge 50\%$ trigger a feed freeze (`macros:freeze:data_feed`), auto-cleared after 2 consecutive healthy cycles.
3. **Fee-viability pre-screening:** Screened candidates pass the `check_fee_viability()` cost gate before strategy execution. Applies a risk-capped cost model with tick-snapping, worst-case fill sizing (entry $+ 0.05\%$ slippage, SL $- 0.05\%$ slippage), and exact statutory charges. All evaluations are logged to `viability_observations`.
4. **Regime & sector selection:** Market regime is classified (trending, ranging, volatile, or risk-off); the sector ranker selects today's focus sector; the screener filters top symbols by liquidity and affordability.
5. **Strategy generation:** Seven built-in strategies — Opening Range Breakout (ORB), VWAP Pullback, Gap-and-Go, Sector Relative Strength, Squeeze Breakout, Mean Reversion, and Donchian Channel Breakout — emit up to 5 trade proposals with entry, SL, TP, and requested position sizing. Each strategy is independently toggleable via environment flags.
6. **Research enrichment & Kronos signal:**
   - Multi-source RSS feeds, notices, and macroeconomic calendars are parsed; LLMs produce bounded scores ($\pm 0.20$ max confidence impact via `LLM_SCORE_INFLUENCE_CAP`); devil's advocate applies critiques; no-trade event windows are marked.
   - Per-symbol Kronos transformer predictions (`NeoQuasar/Kronos-mini`) are retrieved via `KronosClient`. Bounded deltas ($\pm 0.15$ max confidence impact via `KRONOS_SCORE_INFLUENCE_CAP`) are applied post-LLM enrichment via `apply_kronos_signal()`. Trade parameters remain strictly immutable (Security Gate 1).
7. **Critique & allocation:** Proposals are ranked by `adjusted_confidence` descending. The allocator filters out negative-edge ideas (`edge_below_cost`) and selects the top 2 proposals. Research enrichments (including `kronos_signal` JSONB) and decisions are stored in PostgreSQL.
8. **Risk-guard vetting:** The isolated `risk-guard` container checks hard caps (daily loss, equity floor, single-trade risk, sector budget, leverage). It shrinks size before blocking, or rejects with a documented reason. Approved orders are cryptographically signed with HMAC-SHA256.
9. **Execution & monitoring:** The execution service verifies the HMAC signature and submits orders to the PaperBroker ledger (live routing stays disabled). The position monitor runs every 30 seconds to trail stops, manage TP/SL exits, enforce the 15:00 IST entry cutoff, and trigger the 15:20 IST intraday square-off.
10. **Session finalizer & learner update:**
    - At ~15:32 IST, the session finalizer validates the day's full 1m series across all symbols and writes a `session_finalized` DB marker.
    - Post-market at 15:45 IST, `macros-learner` triggers upon detecting `session_finalized`. It resolves shadow proposals, updates empirical-Bayes bandit priors, runs the grid optimizer, checks dual-gate rollback, and commits versioned parameters.

```mermaid
flowchart TD
    A[Scheduler 5m Tick] --> B[Data Agent: Ingest 1m Candles & Persist with HWM]
    B --> C[Fee-Viability Pre-Screen Gate & Observations]
    C --> D[Regime Classifier & Sector Screener]
    D --> E[Strategy Plugins: 5 Proposals Generated]
    E --> F[LLM Research Enrichment & Devil's Advocate]
    F --> G[Kronos Transformer Signal: ±0.15 Bounded Delta]
    G --> H[Proposal Allocator: Top 2 Selected]
    H --> I{Risk-Guard: Hard Caps & Veto}
    I -- Veto / Reject --> J[Audit Log: Store Rejection Reason]
    I -- Approve / Shrink --> K[HMAC Signer: Cryptographic Approval]
    K --> L[Execution Service: Verify Signature]
    L --> M[Paper Broker: Execute & Apply SEBI Fees]
    M --> N[Position Monitor 30s: Trailing SL & 15:20 Square-off]
    N --> O[Session Finalizer 15:32 IST: Validate & Write session_finalized]
    O --> P[Macros-Learner 15:45 IST: Bounded Tuning & Auto-Rollback]
```

---

## 🏛️ Architecture

Macros is designed as a modular monolith with an intentionally isolated risk service. Components operate in separate Docker containers connected through private internal bridge networks.

![Macros Architecture](docs/architecture.png)

### Component Responsibilities

| Component | Service Name | Responsibility | Trust Level |
|---|---|---|---|
| **Core Monolith** | `macros-core` | Scheduler, candle ingestion, 1m raw persistence, regime detection, screener, fee-viability gate, research, Kronos signal client, strategies, allocator. | Strategy, ML & LLM code; holds **no** broker keys or signing secrets. |
| **Risk Guard** | `risk-guard` | Independent deterministic process. Verifies loss caps, equity floor, position size; signs valid orders via HMAC. | High; isolated container; read-only config mount; no LLM. |
| **Execution** | `macros-exec` | Signature verification, PaperBroker simulation, fee/slippage ledger, 30s position monitor. | Holds paper broker state; enforces signature validity before fill. |
| **Self-Tuning Learner** | `macros-learner` | Post-market scheduler (15:45 IST), empirical-Bayes bandit, shadow resolution, grid optimizer, dual-gate rollback, idle backtest sweep. | Isolated learner process; reads `session_finalized` DB row; writes versioned parameters to PostgreSQL. |
| **Kronos ML Microservice** | `kronos` | FastAPI prediction service hosting `NeoQuasar/Kronos-mini` transformer model. Optional container (`profiles: [kronos]`); in-process fallback runs automatically inside `macros-core` when offline. | Advisory signal only; zero broker credentials; non-root user; 3G memory limit. |
| **Dashboard** | `dashboard` | Local desktop console (FastAPI + Jinja2) bound strictly to `127.0.0.1:8080`. Argon2id auth + step-up. | Read-only database access; pause/panic controls require CSRF. |
| **Login Agent** | `upstox-login` | On-demand headless Selenium container for daily Upstox OAuth + TOTP login. | Isolated credentials; writes daily token to Redis with EOD TTL. |
| **Database** | `postgres` | PostgreSQL 16 database storing raw 1m candles, proposals, enrichments, viability observations, session markers, orders, trades, and append-only audit trail. | Internal network only; no host ports exposed. |
| **Cache & Bus** | `redis` | Redis 7 cache storing latest ticks, resampled candles, session tokens, rate limits, and the global kill-switch flag. | Internal network only; password authenticated. |

---

## 🛡️ Safety First

The foundational premise of Macros is that AI and generative components are prone to hallucinations, data drifts, and unexpected outputs. The system enforces zero-trust trading boundaries:

* **Hardware Kill-Switch & Capital Caps:**
  * **Daily Loss Limit (₹1,000 / 10% on ₹10,000 capital):** Freezes all new entry proposals within 30 seconds. Exits, trailing stops, and square-offs continue operating.
  * **Equity Floor (₹8,000):** Absolute minimum capital safeguard; trading freezes permanently if breached.
* **Cryptographically Signed Orders:** The execution service rejects any order without a valid HMAC-SHA256 signature generated by `risk-guard`. Strategy agents and LLMs have no access to the `RISK_SIGNING_KEY`.
* **Zero Order Authority for LLMs:** LLMs produce structured JSON sentiment scores only. A prompt cannot set price, quantity, symbol, stop-loss, or take-profit. Total confidence influence is hard-capped at $\pm 0.20$.
* **Learner Immutability:** The self-learning loop can only modify parameters defined in `PARAM_BOUNDS`. It cannot alter `.env`, `config.py`, hard caps, or risk policies.
* **Static IP Identity Guard:** Pre-flight checks verify the machine's external IP against the broker's whitelisted IP before trading begins.
* **Append-Only Audit Trail:** All proposals, rejections, shrinks, fills, and parameter adjustments are stored permanently in PostgreSQL before execution.

For detailed security analyses, consult the [Threat Model](brain/security/threat-model.md) and [Security Checklist](brain/security/security-checklist.md).

---

## 📦 Features by Layer

### 1. Data & Signal Layer
- [x] Multi-source candle ingestion (Upstox NSE/BSE + CoinDCX crypto) *(Phase 1)*
- [x] Raw 1-minute candle persistence to PostgreSQL with in-memory high-water marks and lazy instrument cache *(Phase 1 & Data Overhaul)*
- [x] Post-market session finalizer (~15:32 IST) validating daily series continuity, OHLC sanity, and writing `session_finalized` markers *(Data Overhaul)*
- [x] Strict candle validation (outliers, zero/negative bounds, timestamp alignment, 5-minute / 15-minute resampler) *(Phase 1)*
- [x] Market regime classification (Trend, Range, High Volatility, Risk-Off) *(Phase 3)*
- [x] Sector ranker with configurable re-evaluation interval (default 30m) *(Phase 3)*
- [x] Risk-capped fee-viability pre-screen gate with worst-case fill sizing and `viability_observations` tracking *(Viability Remodel)*
- [x] Multi-source research parser with free LLM router (Gemini, Groq, OpenRouter) and devil's advocate critique *(Phase 5)*
- [x] Active Kronos transformer prediction engine integration (`NeoQuasar/Kronos-mini`) with independent $\pm 0.15$ confidence cap and Security Gate 1 invariant preservation *(Phase 10)*

### 2. Decision Layer
- [x] Pluggable strategy framework with **7 built-in self-tuning strategies** (see below) *(Phases 4 & Self-Tuning)*
- [x] Automatic volatility-adjusted TP/SL and Wilson-Kelly position sizing *(Phase 4)*
- [x] Adversarial devil's-advocate review with penalty bounding *(Phase 5)*
- [x] Correlated sector risk budgeting and capital allocator (5 proposals $\rightarrow$ top 2 selected) *(Phase 4)*
- [x] Declarative Pine Script v5 import and translation engine *(Phase 11)*
- [x] Multi-armed Thompson-sampling bandit with empirical-Bayes hyper-priors and promotion gate *(Self-Tuning)*

### 3. Execution Layer
- [x] Deterministic `risk-guard` container with shrink-before-reject mechanics *(Phase 2)*
- [x] SEBI-compliant order rate limiter and tick/lot size enforcement *(Phase 2)*
- [x] Full Indian fee and tax calculation engine with realistic slippage *(Phase 2)*
- [x] Continuous 30-second position monitor with trailing stops and 15:20 square-off *(Phase 2)*
- [x] Multi-day delivery (CNC) and CoinDCX leveraged crypto margin trading with strict USD/INR rate guard *(Phase 9 & Crypto Provenance)*
- [ ] Live exchange connectors and automated broker routing *(Phase L — Deferred)*

### 4. Oversight & Learning
- [x] Local web dashboard with 12 operational views and Argon2id session authentication *(Phase 6)*
- [x] Discord notification webhook and owner-authenticated remote pause/panic commands *(Phase 6)*
- [x] Event-driven walk-forward backtester sharing identical cost and fill logic *(Phase 7)*
- [x] Multi-armed bandit strategy weighting and confidence calibration *(Phase 8)*
- [x] Discrete 12-pair grid optimizer with one-change-per-run rule *(Self-Tuning)*
- [x] Dual-gate automated parameter rollback on performance degradation *(Self-Tuning)*
- [x] PostMarketScheduler gating on `session_finalized` with attempt/superseded semantics *(Data Overhaul)*
- [x] Multi-day paper evaluation orchestrator and automated daily reporting *(Phase 12)*

---

## 🖥️ Dashboard Preview

Macros features a local-first, low-latency console bound exclusively to `127.0.0.1:8080`.

<!-- TODO: add dashboard screenshot -->
```
┌────────────────────────────────────────────────────────────────────────────────────────┐
│  🛡️ Macros Console   [ PAPER ]   [ ACTIVE ]   NSE: OPEN   Crypto: ACTIVE   Kill: READY │
├────────────────────────────────────────────────────────────────────────────────────────┤
│  EQUITY: ₹10,000.00 │ TODAY P&L: ₹0.00 (Cap: -₹1,000) │ FLOOR: ₹8,000.00 │ OPEN: 0 / 3   │
├────────────────────────────────────────────────────────────────────────────────────────┤
│  [Navigation Dropdown: Today's Plan ▼]                                                 │
│                                                                                        │
│  Selected Sector: NIFTY AUTO (Regime: Bullish Momentum)                                │
│                                                                                        │
│  Shortlisted Proposals (2 selected from 5 candidates):                                 │
│  ┌──────────┬──────────┬──────┬──────────┬──────────┬─────────┬──────────────┬──────┐  │
│  │ Symbol   │ Strategy │ Side │ Entry    │ SL / TP  │ Risk    │ Verdict      │ Sign │  │
│  ├──────────┼──────────┼──────┼──────────┼──────────┼─────────┼──────────────┼──────┤  │
│  │ TATAMOTORS│ Breakout │ LONG │ ₹980.50  │ 968/1005 │ ₹20.00  │ APPROVED     │ [OK] │  │
│  │ M&M      │ Momentum │ LONG │ ₹2,810.00│ 2775/2880│ ₹18.50  │ SHRUNK (Cap) │ [OK] │  │
│  ├──────────┼──────────┼──────┼──────────┼──────────┼─────────┼──────────────┼──────┤  │
│  │ MARUTI   │ MeanRev  │ LONG │ -        │ -        │ -       │ VETO: Sector │ -    │  │
│  │ BAJAJ-AUTO│Breakout │ LONG │ -        │ -        │ -       │ VETO: Edge   │ -    │  │
│  │ HEROMOTOCO│Momentum │ LONG │ -        │ -        │ -       │ VETO: Rank   │ -    │  │
│  └──────────┴──────────┴──────┴──────────┴──────────┴─────────┴──────────────┴──────┘  │
│                                                                                        │
│  [Logs Tab (Isolated)] • [Panic Square-off (Step-Up Required)] • [Pause Engine]        │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### Operational Views
* **Live Status:** Equity curve, daily P&L vs ₹1,000 limit bar, equity floor meter, active regime, and last 5 cycle actions.
* **Today's Plan:** Screening funnel (Sector $\rightarrow$ scanned symbols $\rightarrow$ 5 proposals $\rightarrow$ 2 selected) with rejection chips (`edge_below_cost`, `risk_cap`, `stale_data`).
* **Positions & Trade History:** Open and closed positions with realized/unrealized P&L, fees, and execution timestamps.
* **AI Analytics:** LLM prediction scores, devil's advocate notes, and Brier calibration charts.
* **Risk Matrix:** Real-time sector exposure breakdown against allocated risk budgets.
* **Health Check & Broker Audit:** Connection status across services, DB/Redis latency, order reconciliation, and fill slippage logs.
* **Learning Changes:** History of parameter adaptations with before/after values, bounds, and rollback triggers.
* **Logs Tab:** Dedicated, isolated log viewer (logs are never rendered across trading views).

---

## 📊 Fee-Aware by Design

Most retail algorithmic strategies fail because they assume frictionless execution. Macros calculates the full statutory Indian fee schedule on every trade before execution:

### Intraday Equity Example (₹5,000 Leg Value)

| Charge | Statutory Rate | Amount (₹) |
|---|---|---|
| **Brokerage** | Lower of ₹20 or 0.1% per leg (both legs) | ₹10.000 |
| **STT (Securities Transaction Tax)** | 0.025% on sell turn-over | ₹1.250 |
| **Exchange Turnover Charges** | ~0.00345% (NSE Equity) | ₹0.345 |
| **SEBI Turnover Charges** | ₹10 per crore | ₹0.010 |
| **GST** | 18% on (Brokerage + Exchange + SEBI) | ₹1.864 |
| **Stamp Duty** | 0.003% on buy turn-over | ₹0.150 |
| **Total Round-Trip Friction** | **~0.272% of traded leg** | **₹13.62** |

> On a starting capital of ₹10,000, a ₹13.62 transaction cost equals **0.14% of account equity**. If a strategy's expected edge is less than the calculated friction, the allocator vetoes the proposal with reason `edge_below_cost`.

---

## 🤖 Seven Self-Tuning Strategies

Macros ships with seven production-ready built-in strategies that share a common fee-aware sizing engine and are continuously self-optimized by a Thompson-sampling bandit learner.

| # | Strategy | `STRATEGY_*_ENABLED` flag | Products | Entry Signal | Regime |
|:---:|---|---|---|---|---|
| 1 | **Opening Range Breakout (ORB)** | `STRATEGY_ORB_ENABLED` | Intraday equity | Close > first-3-bar range high/low + volume 1.5× avg | Trending (ADX > 25) |
| 2 | **VWAP Pullback** | `STRATEGY_VWAP_PULLBACK_ENABLED` | Intraday equity, Crypto | EMA aligned; close re-tests VWAP ± 0.25 ATR; reversal candle | Trending (ADX > 25) |
| 3 | **Gap-and-Go** | `STRATEGY_GAP_AND_GO_ENABLED` | Intraday equity | Gap ≥ 1.5%; close confirms first-15m breakout; volume ≥ 2× avg | Trending (ADX > 25) |
| 4 | **Sector Relative Strength** | `STRATEGY_SECTOR_RS_ENABLED` | Intraday equity | Z-score > 1 vs peer sector + sector trend aligned | Trending (ADX > 25) |
| 5 | **Squeeze Breakout** | `STRATEGY_SQUEEZE_BREAKOUT_ENABLED` | Intraday equity, Crypto | Bollinger inside Keltner (squeeze), then release + momentum | Trending (ADX > 25) |
| 6 | **Mean Reversion** | `STRATEGY_MEAN_REVERSION_ENABLED` | Intraday equity, Crypto | Z-score < −2 + RSI(2) < 10 (or mirror for short); TP = SMA₂₀ | Ranging (ADX < 20) |
| 7 | **Donchian Channel Breakout** | `STRATEGY_DONCHIAN_BREAKOUT_ENABLED` | Delivery equity, Crypto | Close > Donchian-20 high; TP = 3R; multi-day hold | Trending (ADX > 25) |

All strategies:
- Compute SL from ATR; TP from a configurable R-multiple.
- Pass the `cost_R ≤ 0.25` gate before a proposal is emitted — edge must be at least 4× the round-trip fee.
- Use **Wilson-Kelly sizing** (95% lower-bound Wilson score → quarter-Kelly fraction capped at `MAX_RISK_PER_TRADE_PCT`).
- Respect per-strategy product routing flags (`INTRADAY_ENABLED`, `MULTIDAY_ENABLED`, `CRYPTO_ENABLED`).

### Self-Tuning Plumbing

```
StrategyRunner ──► StrategyBandit (Thompson sampling, 7 arms, equal start weights 1/7)
                        │
                        ▼
         BacktestEngine (shared fees.py: 3 profiles — equity_intraday, equity_delivery, crypto)
                        │
                        ▼
         Promotion Gate: ≥100 trades + E>0 + PF>1.3 → PROMOTED (Discord + Dashboard alert)
```

- **Registry** (`core/strategies/runner.py`): All 7 strategies are registered and can be disabled per-flag without code changes.
- **Bandit** (`core/learner/bandit.py`): 7 arms start at exactly 1/7 weight each; dynamic floor budget prevents premature arm starvation.
- **Backtest engine** (`core/backtest/engine.py`): `BacktestPosition.product` routes to `calculate_round_trip_fees()` for accurate per-product fee attribution.
- **Reporter** (`core/learner/reporter.py`): `send_promotion_report()` dispatches colored Discord embeds (🟢 PROMOTED / 🟡 UNPROVEN) after each evaluation window.
- **Dashboard** (`dashboard/data_access.py`): `get_strategy_promotion_status()` surfaces real-time promotion readiness for all 7 strategies.

---

## 🧩 Strategy Plugin Example

Strategies implement a clean, isolated interface. Plugins have no access to network sockets, disk storage, database handles, or broker credentials.

```python
# Planned API: macros/core/strategies/custom_plugin.py
from core.strategies.base import BaseStrategy
from core.strategies.proposal import Proposal, ProposalSide

class EmaVwapCrossStrategy(BaseStrategy):
    name: str = "ema_vwap_cross"
    version: str = "1.0.0"

    def propose(self, ctx) -> list[Proposal]:
        """
        Evaluate candidate symbols using pre-computed technical snapshots.
        Returns up to 5 trade proposals.
        """
        proposals = []
        for symbol, snap in ctx.snapshots.items():
            if snap.ema_fast > snap.ema_slow and snap.close > snap.vwap:
                atr = snap.atr_14
                proposals.append(
                    Proposal(
                        symbol=symbol,
                        strategy=self.name,
                        side=ProposalSide.LONG,
                        entry_price=snap.close,
                        sl=snap.close - (1.5 * atr),
                        tp=snap.close + (3.0 * atr),
                        confidence=0.75,
                        reasoning="EMA fast crossed slow above intraday VWAP."
                    )
                )
        return proposals
```

> **Pine Script Converter:** Macros includes a parser in `macros/pine/` that translates a subset of Pine Script v5 into a declarative JSON Intermediate Representation (IR). The engine evaluates these rules vectorially without executing raw external code.

---

## 🚀 Quick Start

> **Status:** The commands below operate on the completed v1 container architecture in `paper` mode. Live trading is deferred and gated.

### 1. Prerequisites
* Python 3.12+
* Docker Desktop & Docker Compose v2+
* Git

### 2. Installation
```powershell
# Clone the repository
git clone https://github.com/your-username/macros.git
cd macros/macros

# Copy example environment configuration
copy .env.example .env
```

### 3. Generate Dashboard Authentication Hash
Create your secure owner password using the built-in Argon2id generator:
```powershell
python -m utils.hash_password --password "YourSecretPassword"
```
Copy the output `DASHBOARD_PASSWORD_HASH` into your `macros/.env` file.

### 4. Start the Stack
```powershell
docker compose --profile core up -d
```
Access the dashboard at **`http://127.0.0.1:8080`** and log in with your master password.

### Key Configuration Caps

| Setting | Default | Description |
|---|---|---|
| `MACROS_ENV` | `paper` | Operating environment (`paper` or `dev`; `live` is locked). |
| `START_CAPITAL_INR` | `10000.0` | Initial balance allocation in INR. |
| `DAILY_LOSS_LIMIT_INR` | `1000.0` | Max daily loss before entry freeze (10% of start capital). |
| `EQUITY_FLOOR_INR` | `8000.0` | Absolute hard capital floor; stops all trading if hit. |
| `MAX_LEVERAGE` | `5.0` | Hard cap on crypto leverage multipliers. |
| `MAX_RISK_PER_TRADE_PCT` | `2.0` | Max account equity risked on a single trade. |
| `MAX_OPEN_POSITIONS` | `3` | Maximum simultaneous open positions. |
| `ENTRY_CUTOFF_IST` | `15:00` | Time of day after which no new positions may open. |
| `INTRADAY_SQUAREOFF_IST` | `15:20` | Time of day when all open intraday positions square off. |
| `STRATEGY_ORB_ENABLED` | `true` | Enable Opening Range Breakout strategy. |
| `STRATEGY_VWAP_PULLBACK_ENABLED` | `true` | Enable VWAP Pullback strategy. |
| `STRATEGY_GAP_AND_GO_ENABLED` | `true` | Enable Gap-and-Go strategy. |
| `STRATEGY_SECTOR_RS_ENABLED` | `true` | Enable Sector Relative Strength strategy. |
| `STRATEGY_SQUEEZE_BREAKOUT_ENABLED` | `true` | Enable Squeeze Breakout strategy. |
| `STRATEGY_MEAN_REVERSION_ENABLED` | `true` | Enable Mean Reversion strategy. |
| `STRATEGY_DONCHIAN_BREAKOUT_ENABLED` | `true` | Enable Donchian Channel Breakout strategy. |

---

## 🗺️ Roadmap

Development progresses in strict sequential phases with mandatory security gates:

| Phase | Milestone | Focus | Status |
|:---:|---|---|:---:|
| **0** | **Skeleton & CI** | Docker Compose, rootless containers, read-only config mounts, secret audit. | [x] Complete |
| **1** | **Data Layer** | Upstox/CoinDCX historical & 5m candle pipelines, Redis caching, IP guard. | [x] Complete |
| **2** | **Risk Guard & Broker** | Deterministic caps, HMAC order signing, PaperBroker, fee engine, position monitor. | [x] Complete |
| **3** | **Regime & Screener** | Technical indicators, market regime classification, sector ranker, screener. | [x] Complete |
| **4** | **Strategy Engine** | Momentum, Mean Reversion, Breakout plugins, allocator, dynamic sizing. | [x] Complete |
| **5** | **Research & LLM** | News ingestion, multi-LLM router (Gemini/Groq), devil's advocate critique. | [x] Complete |
| **6** | **UI & Discord** | FastAPI dashboard (12 views), Argon2id auth, Discord alerts & remote kill-switch. | [x] Complete |
| **7** | **Backtester** | Event-driven walk-forward backtesting engine with identical paper fees. | [x] Complete |
| **8** | **Self-Learning** | Multi-armed bandit strategy weighting, parameter bounds, auto-rollback. | [x] Complete |
| **9** | **Crypto & Multi-Day** | CoinDCX paper trading, 5x leverage, liquidation engine, delivery CNC. | [x] Complete |
| **10** | **Kronos Signal** | Optional Kronos mini/small transformer signal integration via HuggingFace. | [x] Complete |
| **11** | **Pine Converter** | Declarative Pine Script v5 subset compiler and evaluation runner. | [x] Complete |
| **12** | **Paper Evaluation** | 1–2 week continuous paper simulation, fee audit, and performance verification. | [x] Complete |
| **L** | **Live Arming** | Live exchange routing, static IP binding, broker ledger reconciliation. | ⏸️ *Deferred* |

---

## 🛠️ Tech Stack

<details>
<summary>Click to view detailed technology breakdown</summary>

| Layer | Technology | Details / Rationale |
|---|---|---|
| **Core Runtime** | Python 3.12 | Modern type-hinting, native asyncio concurrency. |
| **Application Framework** | FastAPI + Uvicorn | High-performance dashboard backend and health endpoints. |
| **Database** | PostgreSQL 16 | Relational audit trail, order ledger, time-series bar storage. |
| **Cache & Message State** | Redis 7 | Internal candle caching, rate-limit counters, kill-switch flags. |
| **Data Processing** | NumPy, Pandas | Indicator calculations, vectorized rule parsing, resamplers. |
| **Containerization** | Docker Compose | Multi-container isolation, non-root users, private networking. |
| **Auth & Cryptography** | Argon2id, HMAC-SHA256 | High-memory password hashing and cryptographic order signing. |
| **Testing & Quality** | Pytest, Ruff, MyPy | Strict static type checking, automated unit & integration suites. |
| **LLM Router** | Google Gemini, Groq, OpenRouter | Free-tier sentiment extraction and devil's advocate critique. |

</details>

---

## 🤝 Contributing

We welcome contributions, bug reports, and discussion:

1. **Review Rules:** Read [docs/Rules.md](docs/Rules.md) before submitting pull requests.
2. **Paper-Trading Only:** No live trading code will be accepted into the core repository.
3. **Deterministic Safety:** Changes to risk or sizing logic must include comprehensive unit and property-based tests.
4. **Code Quality:** All submissions must pass `ruff check .`, `mypy`, and the complete `pytest` test suite without warnings.

---

## 🔒 Security

* **Reporting Vulnerabilities:** Please do **not** file public GitHub issues for security vulnerabilities or credential leakage. Refer to [brain/security/threat-model.md](brain/security/threat-model.md) and submit a private advisory through GitHub.
* **Security Gates:** Every phase requires 100% verification against the [Security Checklist](brain/security/security-checklist.md) prior to merging.

---

## 🙏 Acknowledgements

* **[Kronos](https://github.com/shiyu-coder/Kronos)** (MIT License): Model architecture referenced for optional transformer-based price-series prediction.
* **Upstox API**: Specifications and fee schedules for Indian equity capital markets.
* **CoinDCX**: Public market data and order mechanics for cryptocurrency derivatives.

---

## 📄 License

This project is licensed under the terms of the **MIT License**. See the [LICENSE](LICENSE) file for details.
<!-- TODO: Add formal LICENSE text file to repository root -->

---

<div align="center">
  <sub>If this architecture helps your algorithmic research, a star helps others discover the project.</sub>
</div>
