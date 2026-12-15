# Learner & Data Pipeline Diagnosis Report

> **Investigation Date:** 2026-11-02  
> **Target:** `macros-learner` data starvation and execution anomalies  
> **Artifact Path:** `docs/reports/learner_fix_diagnosis.md`

---

## 1.1 Candle Path Investigation

### Database Schema vs Application Code
A critical disconnect was identified between data ingestion in `macros-core` and data reading in `macros-learner`:

| Component | Code Reference | Target Store | Actual Status |
|---|---|---|---|
| **Candle Model** | [`macros/core/data/models.py:73`](file:///d:/project/Marcos/macros/core/data/models.py#L73) | `__tablename__ = "candles"` | Table exists in public schema |
| **Old Report Reference** | `learning_engine_report.md` | `public.candle` | ❌ **Does not exist** (`to_regclass('public.candle') = NULL`) |
| **Historical Ingestion** | [`macros/core/data/collector.py:133`](file:///d:/project/Marcos/macros/core/data/collector.py#L133) | Writes to `Candle` (`candles` table) | ❌ **Dead code in live stack** — only invoked in `tests/test_phase1_data.py` |
| **Live Engine Ingestion** | [`macros/core/engine.py:448-449`](file:///d:/project/Marcos/macros/core/engine.py#L448-L449) | Redis cache (`candles:5m:{symbol}`) | Cached in Redis only; **never persists to PostgreSQL** |
| **Learner Orchestrator** | [`macros/core/learner/orchestrator.py:423`](file:///d:/project/Marcos/macros/core/learner/orchestrator.py#L423) | `select(Candle).order_by(Candle.ts.desc())` | Reads PostgreSQL, where count is **0** |

### Database Verification Query Output
```sql
SELECT COUNT(*), MIN(ts), MAX(ts) FROM candles;
-- Output: count = 0, min = NULL, max = NULL

SELECT to_regclass('public.candle');
-- Output: NULL

SELECT to_regclass('public.candles');
-- Output: candles
```

### Architectural Root Cause
In `core/engine.py:run_cycle()`, when `upstox_client.fetch_intraday_candles()` fetches 1-minute bars from Upstox, they are resampled to 5-minute bars and written solely to Redis via `self.r.set(f"candles:5m:{sym}", ...)` with an expiration TTL of 7200 seconds. There is **zero SQL insertion** into the PostgreSQL `candles` table during the live engine loop.

Consequently, when `core/learner/orchestrator.py:run_idle_backtest_sweep()` queries `select(Candle)` from PostgreSQL, it consistently finds 0 candles and logs:
`"LearnerOrchestrator: insufficient historical candles in DB (0 < 50) — skipping idle backtest sweep"`.

---

## 1.2 Engine Execution Path on 2026-11-02

### Proposals, Decisions & Rejections
A review of the live database and execution logs for 2026-11-02 shows:

1. **Total Proposals in Database**: 6 rows (all from prior testing of crypto symbols: `ETHUSDT`, `SOLUSDT`, `BNBUSDT`).
2. **Proposals Generated on 2026-11-02**: **0**.
3. **Decisions Recorded on 2026-11-02**: **0**. (All 337 recorded decisions in the database date between 2026-10-29 and 2026-10-30).
4. **Primary Rejection Cause**:
   - Every equity symbol evaluated by `macros-core` was rejected in the pre-proposal screening step by the **Fee Viability Gate** in [`macros/core/engine.py:397-422`](file:///d:/project/Marcos/macros/core/engine.py#L397-L422).
   - Upstox API quotes for symbols during non-trading/flat market conditions returned compressed daily ranges (ATR% between 0.13% and 0.44%).
   - On a ₹1,000 capital slice with ₹20/leg brokerage plus STT and GST (~₹42.50 round-trip fee), `cost_in_r` ranged between 1.5R and 4.2R, heavily exceeding `MAX_COST_R = 0.25`.
   - Result: 100% of symbols were skipped with `fee_unviable`, generating zero proposals and zero entries in `predictions`.
5. **Synthetic Data Status**:
   - Synthetic fallback generation in [`macros/core/engine.py:244`](file:///d:/project/Marcos/macros/core/engine.py#L244) (`generate_candles_if_needed`) was blocked because quotes were successfully retrieved from Upstox API, and synthetic data is gated for DEV/paper environments only.

---

## 1.3 Exchange Calendar Verification

### Codebase Audit
- A search for `holiday` or `HOLIDAY` across the codebase revealed **zero holiday calendars or exchange schedule data tables**.
- The only time checks performed are in [`macros/core/learner/scheduler.py:28-34`](file:///d:/project/Marcos/macros/core/learner/scheduler.py#L28-L34) (`is_market_open()`), which only checks weekday (`now.weekday() < 5`) and hours (`09:00 <= now.time() < 15:30`).

### Official NSE Exchange Calendar Verification
- **Date Check**: 2026-11-02 is a **Monday** (`datetime.date(2026, 11, 2).weekday() == 0`).
- **Official NSE Trading Holidays for 2026**:
  The National Stock Exchange of India (NSE) published holiday calendar for 2026 lists the following weekday market holidays in November 2026:
  - **November 10, 2026** (Tuesday): Diwali-Balipratipada
  - **November 24, 2026** (Tuesday): Prakash Gurpurb Sri Guru Nanak Dev Jayanti
  - *Note: Diwali Laxmi Pujan falls on Sunday, November 8, 2026 (special evening Muhurat trading session only).*
- **Conclusion**:
  **Monday, November 2, 2026 was a normal, active trading day on the NSE.**
  The statement in earlier reports describing November 2, 2026 as "Sunday" was factually incorrect.
- **Official Source**: [NSE India Trading Holidays](https://www.nseindia.com/resources/exchange-communication-trading-holidays)

---

## 1.4 Recommendations & Open Items

1. **Immediate Scope**: Document findings in this report and proceed with Phase 2 (Scheduler/Idempotency) and Phase 3 (Learning Engine Correctness).
2. **Open Architectural Item for Pipeline**:
   In `macros/core/engine.py`, add a batch insertion step to persist completed 5-minute candles into the PostgreSQL `candles` table after resampling, matching the query expectations of `macros-learner`.
