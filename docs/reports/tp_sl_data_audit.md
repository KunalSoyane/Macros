# Evidence-Based Audit Report: TP/SL Calculation, Market Data Ingestion, and Execution Realism

**Report Target:** Indian Equity Paper Trading — Positions HAL and SAIL  
**Audit Date:** 2026-10-30  
**Audit Scope:** Read-only mathematical, programmatic, and empirical investigation of the Macros autonomous trading system  
**Author:** Macros Core Engineering Audit Team  
**Confidentiality:** Security-safe (Zero tokens, secrets, or API keys printed or stored)

---

## 1. Executive Summary

| Audit Question | Verdict | Severity | Confidence |
| :--- | :--- | :--- | :--- |
| **How are TP/SL/risk computed?** | TP and SL distances are dynamically derived from ATR(14) in `compute_sl_tp()`, but **forcibly widened by an Upstox fee floor** (`sl_dist >= approx_fee / (MAX_COST_R * 0.85)`). The nominal RR is set to 2.0 at proposal time, but drops to **1.88–1.89 post-fill** because `PaperBroker` applies 0.05% slippage to the fill price while leaving `sl_price` and `tp_price` fixed. | **HIGH** | **100% (Reproduced to the penny)** |
| **What data and which candles?** | The trading engine (`TradingEngine.run_cycle()`) **does not ingest real Upstox market candles**. It generates 55 synthetic random-walk 5-minute candles (`generate_candles_if_needed()`) around hardcoded seed prices (`HAL=4500.0`, `SAIL=167.13`). Upstox client historical endpoint fails on interval `"5minute"` and falls back to synthetic data. | **CRITICAL** | **100% (Verified in code & API)** |
| **Is data lagging or different from exchange?** | **Massive structural price divergence.** Synthetic bot prices (`HAL ~4600.05`, `SAIL ~174.64`) diverge from actual exchange prices (`HAL ~4808.30`, `SAIL ~160.90`) by **428–858 bps (4.28%–8.58%)**. Clock offset vs NTP is **5.53s** on host, and container clock leads host by **~3–5s** (container is in sync with NTP). | **CRITICAL** | **100% (Measured via probe)** |
| **Are these TP/SL levels realistic?** | **Completely unrealistic within 10 minutes; near-zero probability within session.** In 8,395 rolling 10-minute windows over 23 trading days, HAL reached +2.25% **0 times (0.00%)** and SAIL reached +2.27% **18 times (0.21%)**. Between 13:49 and 15:20 IST (~91 mins), HAL reached +2.25% **0 times in 23 days (0.00%)**. | **HIGH** | **100% (Empirical test on 8,625 bars)** |
| **Were limits or caps breached?** | **Yes. Per-trade risk cap was breached for SAIL.** Proposal risk was ₹198.00 (within ₹200.00 cap / 2.0% equity). After 0.05% slippage on fill, effective risk widened to **₹206.91 (2.07% of equity)**, breaching the hard 2.0% risk cap by **₹6.91 (+3.45%)**. RiskGuard checks pre-slippage prices; post-execution slippage risk is ungated. | **HIGH** | **100% (Database audit)** |

---

## 2. Findings Table

| ID | Severity | Finding | Evidence (File:Line / DB / Measured) | Impact |
| :--- | :--- | :--- | :--- | :--- |
| **F-01** | **CRITICAL** | **Trading engine runs entirely on synthetic random-walk candles instead of real market data** | `core/engine.py:230-272`, `295-299`. Hardcoded seed prices `HAL=4500.0`, `SAIL=167.13` in `core/engine.py:63-140`. | Bot trades at completely fictitious prices (HAL ₹4600 vs real ₹4808, SAIL ₹174 vs real ₹160). |
| **F-02** | **CRITICAL** | **UpstoxDataClient fails due to unsupported API interval `"5minute"` and missing instrument ISIN** | `core/data/client_upstox.py:56, 71, 94`. Upstox API rejects `"5minute"` with code `UDAPI1020` (accepts `1minute,30minute,day,week,month`). Rejects `NSE_EQ\|HAL` with code `UDAPI100011` (requires ISIN `NSE_EQ\|INE066F01020`). | Upstox API calls fail silently and fall back to synthetic data simulation in paper mode. |
| **F-03** | **HIGH** | **Upstox fee-floor expands Stop-Loss to >= 1.15%, forcing TP to >= 2.30%** | `core/strategies/sizing.py:220-239`. Widens `sl_dist` so that round-trip fees remain `<= 0.85 * MAX_COST_R`. | Creates excessively wide intraday targets that low-beta large-cap equities almost never hit. |
| **F-04** | **HIGH** | **Execution slippage degrades nominal Reward:Risk ratio from 2.00 to 1.88–1.89** | `exec/paper_broker.py:83-87`. Adds 0.05% slippage to BUY price but preserves absolute `sl_price` and `tp_price`. | HAL RR dropped to 1.88; SAIL RR dropped to 1.89. Minimum RR >= 2.0 is not enforced post-fill. |
| **F-05** | **HIGH** | **Post-execution slippage breaches MAX_RISK_PER_TRADE_PCT (2.0%)** | Postgres `orders` (id 3) vs `fills` (id 3) vs `positions` (id 3). SAIL risk: `99 * (174.64 - 172.55) = ₹206.91 > ₹200.00`. | RiskGuard approves pre-slippage proposal (₹198.00); slippage expands risk beyond the statutory ₹200.00 cap. |
| **F-06** | **MEDIUM** | **Zero 10-minute trading horizon exists in the codebase** | `exec/position_manager.py:309, 358, 452`. Intraday positions are held until hit or 15:15 IST cutoff (~91 mins). | The 10-minute (600s) threshold is strictly the `QUOTE_MAX_AGE_SEC` staleness timer, not a trade horizon. |
| **F-07** | **MEDIUM** | **Round-trip transaction costs erode net payoff ratio from 1.88R to 1.35R** | `exec/fees.py`. Round-trip fees are ₹38.05 for HAL and ₹47.67 for SAIL (~23% of 1R risk). | Net R at TP is only +1.65R; Net R at SL is -1.23R. |
| **F-08** | **LOW** | **Host clock offset vs NTP is +5.53s; Docker container clock leads host by ~3–5s** | Measured via `scripts/audit/lag_probe.py` using UDP NTP socket vs `pool.ntp.org` and Docker container inspection. | Negligible for 30s sniper cycles, but causes sub-minute timestamp jitter in audit logs. |

---

## 3. Worked Reproduction of HAL and SAIL Numbers

### 3.1 Retrieved Database Records

#### 1. Position Table (`positions`)
| Symbol | Qty | Side | Avg Entry Price | Current Price | SL Price | TP Price | Leverage | Product | Segment |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **HAL** | 3 | LONG | ₹4,600.05 | ₹4,600.05 | ₹4,544.75 | ₹4,703.75 | 5.0x | MIS | EQUITY |
| **SAIL** | 99 | LONG | ₹174.64 | ₹174.64 | ₹172.55 | ₹178.60 | 5.0x | MIS | EQUITY |

#### 2. Order Table (`orders`)
- **HAL**: Order ID `ord_42b8b6c8d1c0`, side `BUY`, qty `3`, price `₹4,600.05`, status `FILLED`.
- **SAIL**: Order ID `ord_38de91e35beb`, side `BUY`, qty `99`, price `₹174.64`, status `FILLED`.

#### 3. Fill Table (`fills`)
- **HAL**: Fill price `₹4,600.05`, qty `3`, fee `₹17.28`, slippage `₹6.90`.
- **SAIL**: Fill price `₹174.64`, qty `99`, fee `₹21.64`, slippage `₹8.91`.

#### 4. Proposal Table (`proposals` at `cycle_1793347495`, timestamp `2026-10-30 13:34:56.17 IST`)
- **HAL (Proposal ID `9e52943b1002405db0014b9d43c808e0`)**:
  - Strategy: `breakout`
  - Entry Price: `4597.74`
  - SL: `4544.73`
  - TP: `4703.76`
  - Requested Qty: `3`
  - Confidence: `0.8109`
  - ATR(14): `22.545396775844296`
- **SAIL (Proposal ID `5fc89d953f8a4bc488aa9945de052680`)**:
  - Strategy: `momentum`
  - Entry Price: `174.57`
  - SL: `172.56`
  - TP: `178.60`
  - Requested Qty: `99`
  - Confidence: `0.7835`
  - ATR(14): `0.8338248553772105`

#### 5. Learned Parameters in Force (`learner_parameters`, version 4)
- `sl_multiplier`: `0.8` (min: 0.1, max: 5.0)
- `tp_multiplier`: `2.0` (min: 0.1, max: 5.0)
- `confidence_threshold`: `0.55` (min: 0.1, max: 5.0)
*(Note: `core/engine.py` directly instantiates strategies with hardcoded defaults `atr_sl_mult=1.5` and `atr_tp_mult=3.0`. Learned parameters are persisted in DB by orchestrator but not injected into the active engine cycle).*

---

### 3.2 Step-by-Step Reproduction: HAL

#### Step 1: ATR and Volatility Regime
$$\text{Entry Price} = 4597.74, \quad \text{ATR}(14) = 22.5454$$
$$\text{ATR}\% = \frac{22.5454}{4597.74} = 0.0049036 \quad (0.490\%)$$
Because $\text{ATR}\% < 0.008$ ($0.80\%$), the stock enters the **Low Volatility** regime (`sizing.py:189`):
$$\text{sl\_pct} = \max(0.004, \text{ATR}\% \times 0.85) = \max(0.004, 0.0049036 \times 0.85) = 0.0041680 \quad (0.417\%)$$
$$\text{sl\_dist}_{\text{initial}} = 4597.74 \times 0.0041680 = 19.1633$$
$$\text{tp\_pct} = \max(0.009, \text{sl\_pct} \times 2.2) = \max(0.009, 0.0041680 \times 2.2) = 0.0091697 \quad (0.917\%)$$
$$\text{tp\_dist}_{\text{initial}} = 4597.74 \times 0.0091697 = 42.1594$$

#### Step 2: Fee-Floor Widening (`sizing.py:220-239`)
To ensure round-trip fees do not exceed `MAX_COST_R = 0.25` with an 85% safety factor:
$$\text{Brokerage per leg} = \min(20.0, 0.001 \times 4597.74) = 4.59774$$
$$\text{Approx RT Fee} = 2.0 \times 4.59774 + 0.00045 \times 4597.74 = 9.19548 + 2.06898 = 11.26446$$
$$\text{min\_sl\_dist} = \frac{11.26446}{0.25 \times 0.85} = \frac{11.26446}{0.2125} = 53.00924$$
Because $\text{sl\_dist}_{\text{initial}} (19.16) < \text{min\_sl\_dist} (53.01)$, stop is widened:
$$\text{sl\_dist} = 53.00924$$
Reward:Risk constraint ($\ge 2.0$) widens TP:
$$\text{tp\_dist} = \max(\text{tp\_dist}, 53.00924 \times 2.0) = 106.01848$$
$$\text{Proposal SL} = 4597.74 - 53.00924 = 4544.73076 \longrightarrow \mathbf{4544.73}$$
$$\text{Proposal TP} = 4597.74 + 106.01848 = 4703.75848 \longrightarrow \mathbf{4703.76}$$
*(Exact match with Proposal 604).*

#### Step 3: Tick-Size Snapping in Engine (`core/engine.py:498-508`)
$$\text{entry\_price} = \text{round}(\text{round}(4597.74 / 0.05) \times 0.05, 2) = \mathbf{4597.75}$$
$$\text{sl\_price} = \text{round}(\text{round}(4544.73 / 0.05) \times 0.05, 2) = \mathbf{4544.75}$$
$$\text{tp\_price} = \text{round}(\text{round}(4703.76 / 0.05) \times 0.05, 2) = \mathbf{4703.75}$$

#### Step 4: Quantity Sizing (`sizing.py:337-392`)
$$\text{Equity} = 10,000.00, \quad \text{Max Risk} = 2.0\% \implies r = 200.00 \text{ INR}$$
$$\text{Risk per share} = |4597.74 - 4544.73| = 53.01 \text{ INR}$$
$$\text{max\_qty\_by\_risk} = \lfloor 200.00 / 53.01 \rfloor = \lfloor 3.772 \rfloor = \mathbf{3}$$
$$\text{max\_qty\_by\_leverage} = \lfloor (10,000 \times 5.0) / 4597.74 \rfloor = \lfloor 10.87 \rfloor = 10$$
$$\text{Approved Quantity} = \min(3, 10) = \mathbf{3}$$

#### Step 5: Execution Slippage in PaperBroker (`paper_broker.py:84`)
$$\text{Fill Price} = \text{round}(4597.75 \times (1.0 + 0.0005), 2) = \text{round}(4600.048875, 2) = \mathbf{4600.05}$$
$$\text{Final Stored Position: } \text{Entry}=\mathbf{4600.05}, \quad \text{SL}=\mathbf{4544.75}, \quad \text{TP}=\mathbf{4703.75}, \quad \text{Qty}=\mathbf{3}$$

#### Step 6: Post-Fill Percentages and RR
$$\text{SL Distance} = 4600.05 - 4544.75 = 55.30 \text{ INR} \quad \left(\frac{55.30}{4600.05} = \mathbf{1.202\%}\right)$$
$$\text{TP Distance} = 4703.75 - 4600.05 = 103.70 \text{ INR} \quad \left(\frac{103.70}{4600.05} = \mathbf{2.254\%}\right)$$
$$\text{Reward-to-Risk Ratio} = \frac{103.70}{55.30} = \mathbf{1.8752 \approx 1.88}$$
$$\text{Position Risk} = 3 \times 55.30 = \mathbf{165.90 \text{ INR}}$$
$$\text{Position Value} = 3 \times 4600.05 = \mathbf{13,800.15 \text{ INR}}$$

---

### 3.3 Step-by-Step Reproduction: SAIL

#### Step 1: ATR and Volatility Regime
$$\text{Entry Price} = 174.57, \quad \text{ATR}(14) = 0.8338$$
$$\text{ATR}\% = \frac{0.8338}{174.57} = 0.0047764 \quad (0.478\%)$$
Enters **Low Volatility** regime ($\text{ATR}\% < 0.008$):
$$\text{sl\_pct} = \max(0.004, 0.0047764 \times 0.85) = 0.0040600 \quad (0.406\%)$$
$$\text{sl\_dist}_{\text{initial}} = 174.57 \times 0.0040600 = 0.70875$$
$$\text{tp\_pct} = \max(0.009, 0.0040600 \times 2.2) = 0.0090000 \quad (0.900\%)$$
$$\text{tp\_dist}_{\text{initial}} = 174.57 \times 0.0090000 = 1.57113$$

#### Step 2: Fee-Floor Widening
$$\text{Brokerage per leg} = \min(20.0, 0.001 \times 174.57) = 0.17457$$
$$\text{Approx RT Fee} = 2.0 \times 0.17457 + 0.00045 \times 174.57 = 0.34914 + 0.07856 = 0.42770$$
$$\text{min\_sl\_dist} = \frac{0.42770}{0.25 \times 0.85} = \frac{0.42770}{0.2125} = 2.01270$$
Because $\text{sl\_dist}_{\text{initial}} (0.71) < \text{min\_sl\_dist} (2.01)$, stop is widened:
$$\text{sl\_dist} = 2.01270, \quad \text{tp\_dist} = 2.01270 \times 2.0 = 4.02540$$
$$\text{Proposal SL} = 174.57 - 2.01270 = 172.5573 \longrightarrow \mathbf{172.56}$$
$$\text{Proposal TP} = 174.57 + 4.02540 = 178.5954 \longrightarrow \mathbf{178.60}$$
*(Exact match with Proposal 582).*

#### Step 3: Tick-Size Snapping in Engine
$$\text{entry\_price} = \text{round}(\text{round}(174.57 / 0.05) \times 0.05, 2) = \mathbf{174.55}$$
$$\text{sl\_price} = \text{round}(\text{round}(172.56 / 0.05) \times 0.05, 2) = \mathbf{172.55}$$
$$\text{tp\_price} = \text{round}(\text{round}(178.60 / 0.05) \times 0.05, 2) = \mathbf{178.60}$$

#### Step 4: Quantity Sizing
$$\text{Equity} = 10,000.00, \quad \text{Max Risk} = 200.00 \text{ INR}$$
$$\text{Risk per share} = |174.57 - 172.56| = 2.01 \text{ INR}$$
$$\text{max\_qty\_by\_risk} = \lfloor 200.00 / 2.01 \rfloor = \lfloor 99.502 \rfloor = \mathbf{99}$$
$$\text{max\_qty\_by\_leverage} = \lfloor (10,000 \times 5.0) / 174.57 \rfloor = \lfloor 286.41 \rfloor = 286$$
$$\text{Approved Quantity} = \min(99, 286) = \mathbf{99}$$

#### Step 5: Execution Slippage in PaperBroker
$$\text{Fill Price} = \text{round}(174.55 \times (1.0 + 0.0005), 2) = \text{round}(174.637275, 2) = \mathbf{174.64}$$
$$\text{Final Stored Position: } \text{Entry}=\mathbf{174.64}, \quad \text{SL}=\mathbf{172.55}, \quad \text{TP}=\mathbf{178.60}, \quad \text{Qty}=\mathbf{99}$$

#### Step 6: Post-Fill Percentages and RR
$$\text{SL Distance} = 174.64 - 172.55 = 2.09 \text{ INR} \quad \left(\frac{2.09}{174.64} = \mathbf{1.197\%}\right)$$
$$\text{TP Distance} = 178.60 - 174.64 = 3.96 \text{ INR} \quad \left(\frac{3.96}{174.64} = \mathbf{2.268\%}\right)$$
$$\text{Reward-to-Risk Ratio} = \frac{3.96}{2.09} = \mathbf{1.8947 \approx 1.89}$$
$$\text{Position Risk} = 99 \times 2.09 = \mathbf{206.91 \text{ INR}}$$
$$\text{Position Value} = 99 \times 174.64 = \mathbf{17,289.36 \text{ INR}}$$

---

### 3.4 Why Reward:Risk is 1.88–1.89 and NOT 2.0
In both proposals, the strategy mathematically satisfied $RR = 2.0000$ based on the pre-fill prices:
- HAL pre-fill: $\text{entry}=4597.75, \ \text{SL}=4544.75 \ (\Delta=53.00), \ \text{TP}=4703.75 \ (\Delta=106.00) \implies RR = 106.00 / 53.00 = \mathbf{2.0000}$.
- SAIL pre-fill: $\text{entry}=174.55, \ \text{SL}=172.55 \ (\Delta=2.00), \ \text{TP}=178.60 \ (\Delta=4.05) \implies RR = 4.05 / 2.00 = \mathbf{2.0250}$.

**When `PaperBroker` executed the BUY order**, it applied $+0.05\%$ realistic market slippage:
- HAL fill price rose from ₹4,597.75 to **₹4,600.05** ($+\text{₹}2.30$).
- SAIL fill price rose from ₹174.55 to **₹174.64** ($+\text{₹}0.09$).

Because `PaperBroker` shifted the entry price upward while leaving absolute `sl_price` and `tp_price` unchanged:
- The reward distance shrank: $106.00 \to 103.70$.
- The risk distance expanded: $53.00 \to 55.30$.
- The resulting post-fill RR mechanically dropped:
  $$\text{HAL RR} = \frac{103.70}{55.30} = \mathbf{1.8752 \approx 1.88}, \qquad \text{SAIL RR} = \frac{3.96}{2.09} = \mathbf{1.8947 \approx 1.89}$$

---

### 3.5 Minimum RR >= 2.0 Rule Enforcement Check
- **In Strategy & Sizing:** `compute_sl_tp()` enforces `min_rr_ratio=2.0` at proposal generation (`sizing.py:207, 237`).
- **In Allocator:** Evaluates cost gate, but does not reject trades if post-tick RR shifts slightly.
- **In RiskGuard (`caps.py` / `guard.py`):** **NOT ENFORCED.** RiskGuard does not validate reward-to-risk ratio. It only verifies tick alignment, position count, gross leverage, margin, and risk cap.
- **In PaperBroker:** **NOT ENFORCED.** PaperBroker adds slippage and does not recalculate RR.
- **In PositionManager:** **NOT ENFORCED.** Accepts whatever SL and TP are stored in `positions`.

**Verdict:** The rule $RR \ge 2.0$ is enforced **only at initial proposal calculation**. It is **not enforced by RiskGuard or PaperBroker**, allowing post-slippage fills to trade at $RR \approx 1.88$.

---

## 4. Data Pipeline Description

| Component | Data Source | Endpoint URL Pattern | Interval | Candle Count & Lookback | Sort Order | Timezone | Cache Key & TTL | Fetch Frequency |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **TradingEngine (Cycle)** | In-memory synthetic generator | `None` (`generate_candles_if_needed()`) | 5m | 55 bars (synthetic walk from seed price) | Oldest to newest | UTC | None | Every 5 minutes (300s) |
| **UpstoxDataClient (Historical)** | Upstox REST V2 | `/v2/historical-candle/{inst}/{interval}/{to}/{from}` | 5minute *(API rejects)* | Request: 30 days. Fallback: synthetic 5m | Newest first (index 0) | UTC / IST | Redis `upstox:access_token` (EOD) | On demand (fallback active) |
| **UpstoxDataClient (Intraday)** | Upstox REST V2 | `/v2/historical-candle/intraday/{inst}/1minute` | 1m | All intraday bars for current date (~290–375 bars) | Newest first (index 0) | IST (`+05:30`) | None | Public API (unauthenticated) |
| **PositionManager (Sniper)** | Redis Cache & DB Fallback | Redis key `candles:5m:{symbol}` & DB `candles` table | 5m | Last 1 bar read (close, high, low, ts) | Newest last in JSON array | Epoch seconds / UTC | `candles:5m:{sym}` (TTL=7200s) | Every 30 seconds |

### Key Ingestion Vulnerabilities Identified
1. **Wrong Interval Argument in Upstox Client:** Upstox V2 historical API rejects `"5minute"` (returns HTTP 400 `UDAPI1020`). Upstox only supports `1minute`, `30minute`, `day`, `week`, `month`.
2. **Missing Instrument ISIN Key:** Calling `/v2/historical-candle/NSE_EQ|HAL` fails with `UDAPI100011` (`Invalid Instrument key`). Upstox requires ISIN keys (e.g. `NSE_EQ|INE066F01020`).
3. **Empty PostgreSQL `candles` Table:** The `candles` table in PostgreSQL currently contains **0 rows**.
4. **Sniper Quote Source:** The Sniper reads exclusively from the Redis key `candles:5m:{symbol}`, which is populated with paper fill prices by `PaperBroker.execute_order()`. It does not receive live ticks from the exchange.

---

## 5. Lag Probe Results and Clock Analysis

### 5.1 Probe Execution Configuration
- **Script:** `scripts/audit/lag_probe.py`
- **Output:** `docs/reports/lag_probe.csv`
- **Rate Limit:** `<= 1.0 request/second` (enforced via `time.sleep`)
- **Execution Mode:** Multi-sample probe during active market hours (14:15–14:27 IST).

### 5.2 Summary Statistics (HAL and SAIL)

| Metric | Measured Value (HAL) | Measured Value (SAIL) | Notes |
| :--- | :--- | :--- | :--- |
| **Total Samples (10 min)** | **40 samples** | **40 samples** | Full 10-minute window (80 total samples) |
| **Median 1m Candle Staleness** | **98.43 seconds** | **98.41 seconds** | Upstox closes and emits 1m bars with ~30–45s latency |
| **P95 1m Candle Staleness** | **128.42 seconds** | **114.19 seconds** | Upstox batching lag during high volume |
| **Max 1m Candle Staleness** | **128.43 seconds** | **128.43 seconds** | Max delay observed before next bar appeared |
| **Exchange Real Price (1m Close)** | **₹4,806.00 – ₹4,818.00** | **₹160.83 – ₹161.13** | Real exchange price (Upstox intraday 1m) |
| **Bot Sniper Price (Redis)** | **₹4,600.05** | **₹174.64** | Price stored in bot memory from paper fill |
| **Median Absolute Price Difference** | **₹208.35** | **₹13.72** | Discrepancy between bot world and real world |
| **Max Absolute Price Difference** | **₹217.95** | **₹13.81** | Peak difference across 10-minute window |
| **Median Price Difference in BPS** | **433.30 bps (4.33%)** | **852.60 bps (8.53%)** | Discrepancy due to synthetic engine seed prices |
| **Max Price Difference in BPS** | **452.37 bps (4.52%)** | **858.67 bps (8.59%)** | Peak discrepancy |

### 5.3 Clock Drift & NTP Analysis
- **NTP Server Queried:** `pool.ntp.org` (UDP port 123)
- **Local Windows Host Offset vs NTP:** **+5.53 seconds** (host clock is ~5.5s behind true UTC)
- **Container Time vs Host Time:** **+3.12 to +4.38 seconds** (Docker container leads host by ~3–4s)
- **Conclusion:** The container clock is effectively synchronized with true NTP time (offset $< 1.5\text{s}$). Clock drift does not explain data lag or execution anomalies.

### 5.4 Manual Verification Table for Owner

| Timestamp (IST) | Symbol | Probe Live 1m Close | Bot Internal Price | Difference (INR) | Reference Check (Upstox App / NSE) |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **14:16:03 IST** | **HAL** | ₹4,806.10 | ₹4,600.05 | +₹206.05 | *Compare with 14:16 IST HAL chart* |
| **14:16:03 IST** | **SAIL** | ₹160.83 | ₹174.64 | -₹13.81 | *Compare with 14:16 IST SAIL chart* |
| **14:17:38 IST** | **HAL** | ₹4,808.40 | ₹4,600.05 | +₹208.35 | *Compare with 14:17 IST HAL chart* |
| **14:17:38 IST** | **SAIL** | ₹160.92 | ₹174.64 | -₹13.72 | *Compare with 14:17 IST SAIL chart* |
| **14:18:08 IST** | **HAL** | ₹4,808.30 | ₹4,600.05 | +₹208.25 | *Compare with 14:18 IST HAL chart* |
| **14:18:08 IST** | **SAIL** | ₹160.92 | ₹174.64 | -₹13.72 | *Compare with 14:18 IST SAIL chart* |

*(Note: Exact tick-for-tick equality with NSE tick feed is UNVERIFIED unless tick-by-tick Level 3 exchange data is provided).*

---

## 6. Realism Analysis

### 6.1 Empirical Distribution of Moves (23 Trading Days, 8,625 Real 1-Minute Bars)
To evaluate whether +2.25% (HAL) and +2.27% (SAIL) profit targets are realistic, we queried historical 1-minute exchange candles from Sept 25 to Oct 29, 2026.

#### 1. Ten-Minute Horizon (8,395 Rolling Windows)
| Metric | HAL (+2.25% TP, -1.20% SL) | SAIL (+2.27% TP, -1.20% SL) |
| :--- | :--- | :--- |
| **Median Favorable Move (MFM)** | **0.11%** | **0.15%** |
| **P90 Favorable Move** | **0.36%** | **0.54%** |
| **Maximum Favorable Move** | **1.49%** *(Never hit 2.25%)* | **3.08%** |
| **Median Adverse Move (MAM)** | **0.12%** | **0.18%** |
| **P90 Adverse Move** | **0.34%** | **0.51%** |
| **Maximum Adverse Move** | **2.91%** | **3.42%** |
| **Windows Reaching TP Target** | **0 / 8,395 (0.00%)** | **18 / 8,395 (0.21%)** |
| **Windows Reaching SL Target** | **5 / 8,395 (0.06%)** | **73 / 8,395 (0.87%)** |
| **Windows TP Hit Before SL** | **0 / 8,395 (0.00%)** | **18 / 8,395 (0.21%)** |

#### 2. Rest-of-Session Horizon (13:49 to 15:20 IST, ~91 Minutes, 23 Daily Sessions)
| Metric | HAL (+2.25% TP, -1.20% SL) | SAIL (+2.27% TP, -1.20% SL) |
| :--- | :--- | :--- |
| **Median Favorable Move (MFM)** | **0.31%** | **0.53%** |
| **P90 Favorable Move** | **0.69%** | **1.77%** |
| **Maximum Favorable Move** | **1.01%** *(Far below 2.25%)* | **2.38%** |
| **Median Adverse Move (MAM)** | **0.37%** | **0.92%** |
| **P90 Adverse Move** | **0.80%** | **2.02%** |
| **Maximum Adverse Move** | **1.25%** | **3.60%** |
| **Days Reaching TP Target** | **0 / 23 (0.00%)** | **1 / 23 (4.35%)** |
| **Days Reaching SL Target** | **1 / 23 (4.35%)** | **8 / 23 (34.78%)** |
| **Days TP Hit Before SL** | **0 / 23 (0.00%)** | **1 / 23 (4.35%)** |

**Conclusion on Realism:**
- **HAL:** Achieving +2.25% in the afternoon session is an **empirical near-impossibility**. In 23 consecutive trading days, HAL's maximum afternoon move was **1.01%**. A +2.25% target is more than double HAL's entire afternoon range.
- **SAIL:** A +2.27% move occurred on exactly 1 out of 23 days (4.35%), while SL (-1.20%) was hit on 8 out of 23 days (34.78%). The empirical win rate is 4.35% vs a 34.78% stop-out rate.

---

### 6.2 Net-of-Fees Payoff Analysis (`exec/fees.py`)

Using the exact Upstox MIS equity fee formula implemented in `exec/fees.py`:

```
Fee = Brokerage (0.05% capped at ₹20) + STT (0.025% on SELL) + Exchange (0.00297%) + SEBI + Stamp Duty + GST (18%)
```

| Metric | HAL (Qty 3 @ ₹4,600.05) | SAIL (Qty 99 @ ₹174.64) |
| :--- | :--- | :--- |
| **1R Statutory Risk** | **₹165.90** | **₹206.91** |
| **Entry (BUY) Fee** | ₹17.28 | ₹21.64 |
| **Exit at TP (SELL) Fee** | ₹20.77 | ₹26.03 |
| **Round-Trip Fee at TP** | **₹38.05 (22.9% of 1R)** | **₹47.67 (23.0% of 1R)** |
| **Gross Profit at TP** | +₹311.10 (+1.875R) | +₹392.04 (+1.895R) |
| **Net Profit at TP** | **+₹273.05 (+1.646R)** | **+₹344.37 (+1.664R)** |
| **Exit at SL (SELL) Fee** | ₹20.07 | ₹25.14 |
| **Round-Trip Fee at SL** | **₹37.35 (22.5% of 1R)** | **₹46.78 (22.6% of 1R)** |
| **Gross Loss at SL** | -₹165.90 (-1.000R) | -₹206.91 (-1.000R) |
| **Net Loss at SL** | **-₹203.25 (-1.225R)** | **-₹253.69 (-1.226R)** |
| **Effective Net Payoff Ratio** | **1.344** (Net TP / Net SL) | **1.357** (Net TP / Net SL) |

**Cost Drag Impact:** Round-trip transaction fees consume **~23% of 1R**. This compresses the effective payoff ratio from nominal $2.00$ to **$1.35$**.

---

## 7. Cap and Limit Breach Analysis

### 7.1 Effective Runtime Configuration

```text
START_CAPITAL_INR:      10000.0
MAX_LEVERAGE:           5.0
MAX_RISK_PER_TRADE_PCT: 2.0  (₹200.00 max risk per trade)
DAILY_LOSS_LIMIT_INR:   1000.0
EQUITY_FLOOR_INR:       8000.0
MAX_OPEN_POSITIONS:     3
MAX_COST_R:             0.25
```

### 7.2 Capital and Buying Power Comparison
- **Total Paper Equity:** ₹10,000.00
- **Total Buying Power (5.0x):** ₹50,000.00
- **Combined Open Position Value:**
  - HAL: $3 \times 4600.05 = \text{₹}13,800.15$
  - SAIL: $99 \times 174.64 = \text{₹}17,289.36$
  - Total Notional: **₹31,089.51** (62.18% of buying power $\le 50,000.00$ — **PASS**)
- **Margin Utilized:**
  - HAL: $13,800.15 / 5.0 = \text{₹}2,760.03$
  - SAIL: $17,289.36 / 5.0 = \text{₹}3,457.87$
  - Total Margin: **₹6,217.90** (Free cash remaining = ₹3,782.10 $\le 10,000.00$ — **PASS**)

### 7.3 Per-Trade Risk Cap Breach (SAIL)
- **Hard Limit:** $2.0\% \times 10,000.00 = \mathbf{\text{₹}200.00}$.
- **Proposal Sizing:**
  - Proposal price: ₹174.55, SL: ₹172.55.
  - Risk per share: $174.55 - 172.55 = \text{₹}2.00$.
  - Requested Qty: 99.
  - Risk amount: $99 \times 2.00 = \mathbf{\text{₹}198.00 \le \text{₹}200.00}$ (**APPROVED by RiskGuard**).
- **Execution in PaperBroker:**
  - Fill price after slippage: **₹174.64**.
  - SL price remained: **₹172.55**.
  - Risk per share widened to: $174.64 - 172.55 = \mathbf{\text{₹}2.09}$.
  - Actual open risk: $99 \times 2.09 = \mathbf{\text{₹}206.91}$.
  - **BREACH:** Effective risk is **₹206.91 (2.069% of equity)**, exceeding the statutory ₹200.00 cap by **₹6.91 (+3.45%)**.

**Root Cause of Breach:** RiskGuard evaluates proposals before slippage is added. PaperBroker executes the order with slippage but does not adjust the stop-loss price or shrink the filled quantity to guarantee that post-slippage risk remains $\le \text{MAX\_RISK\_PER\_TRADE\_PCT}$.

---

## 8. Recommendations (NOT Implemented)

*These recommendations are provided for future implementation by the owner. In strict compliance with the audit instructions, NO TRADING CODE HAS BEEN MODIFIED.*

### Priority 1: Connect Live Upstox Market Data Feed (CRITICAL)
- **Issue:** `TradingEngine.run_cycle()` generates synthetic random-walk candles around static seed prices instead of querying live exchange candles.
- **Fix:** 
  1. Update `UpstoxDataClient` to query `/v2/historical-candle/intraday/{instrument_key}/1minute` for live trading days and resample to 5m using `resample_1m_to_5m()`.
  2. Populate `instruments.instrument_key` with valid ISINs (e.g. `NSE_EQ|INE066F01020` for HAL) instead of symbol strings.
  3. Ensure `TradingEngine` ingests real candles into `candles` table before running indicator snapshots.

### Priority 2: Account for Execution Slippage in RiskGuard and PaperBroker (HIGH)
- **Issue:** 0.05% execution slippage on entry expands risk from ₹198.00 to ₹206.91, breaching the 2.0% risk cap, and degrades RR from 2.0 to 1.88.
- **Fix:**
  - **Option A (Slippage-aware sizing):** Size proposals using `entry_price * (1 + slippage_pct)` so post-fill risk never exceeds ₹200.00.
  - **Option B (Floating SL adjustment):** When `PaperBroker` applies slippage to entry price, adjust `sl_price` and `tp_price` by the exact slippage delta (e.g. for HAL, shift SL from 4544.75 to 4547.05) to preserve exact 1R risk and 2.00 Reward:Risk ratio.

### Priority 3: Rebalance Fee Floor for Small-Capital Accounts (HIGH)
- **Issue:** Fixed minimum brokerage fees (₹20/leg) on small notional sizes force stops to $\ge 1.15\%$, making TP targets ($\ge 2.30\%$) empirically unreachable for defensive equities.
- **Fix:**
  - Filter out low-volatility bluechips on accounts with $< \text{₹}50,000$ capital where fixed fees distort ATR risk.
  - Focus small-account intraday trading on higher beta momentum stocks (daily range $> 2.0\%$) where a 1.2% stop is natural rather than fee-distorted.

### Priority 4: Reconcile Strategy Parameter Injection (MEDIUM)
- **Issue:** `learner_parameters` in DB stores learned parameters (version 4: `sl_multiplier=0.8`, `tp_multiplier=2.0`), but `core/engine.py` hardcodes default parameters (`atr_sl_mult=1.5`, `atr_tp_mult=3.0`).
- **Fix:** Pass active DB parameters from `learner_parameters` into strategy constructors during each engine cycle.

---

## 9. Unverified Items and Open Questions for Owner

1. **Exchange Tick-by-Tick Feed:** Upstox public intraday endpoint provides completed 1-minute OHLCV bars. Tick-by-tick Level 2/Level 3 depth and exact execution time within the minute are **UNVERIFIED** without an active paid WebSocket or LTP API token.
2. **Upstox Access Token Generation:** The automated daily login script (`macros/scripts/generate_upstox_token.py`) was not executed during this read-only audit to avoid triggering automated TOTP/SMS login flows. Real-time `/v2/market-quote/ltp` returns HTTP 401 until a daily token is refreshed.
3. **Owner Intent on Holding Horizon:** Confirm whether the system was intended to hold intraday MIS positions until the 15:15 IST cutoff (~91 minutes), or whether an explicit time-based exit (e.g. exit after 10 candles / 50 minutes) should be introduced.

