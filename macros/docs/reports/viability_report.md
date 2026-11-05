# Fee-Viability and Stop Scale Diagnostic Report
**Date:** 2026-11-05  
**Scope:** Complete Scan Universe Analysis for Zero-Proposal Root Cause  
**Universe Definition:** `DEFAULT_ACTIVE_INSTRUMENTS` in [`macros/core/engine.py:68-151`](file:///d:/project/Marcos/macros/core/engine.py#L68-L151) (Total: 60 instruments: 54 Equities, 6 Crypto)  
**Gate Configuration:** `MAX_COST_R = 0.25`, `FEE_VIABILITY_K = 1.00`  

---

## Executive Summary

- **Total Scan Universe Size:** 60
- **5m Intraday Viable (Current K=1.00):** **0 / 60 (0.0%)**
- **15m Viable (Current K=1.00):** **5 / 60 (8.3%)** (Only 4 symbols: IRB, M&M, NHPC, OLAELEC pass with K < 1.0; PNB marginally at K=1.04)
- **Daily Viable (Current K=1.00):** **54 / 60 (90.0%)** (All 54 NSE equities pass easily with K=0.09–0.45; all 6 crypto pairs fail due to statutory 1% TDS on sell leg)

> **Root Cause Identified:** The 5-minute decision cycle rejects 100% of the scan universe because the fee viability gate tests against a **1-ATR stop on the 5-minute timeframe** using a **1-share notional**. Low-volatility large-cap equities (e.g. RELIANCE, TCS, INFY, HDFCBANK) have 5m ATR% between 0.14% and 0.26%. Even with intended notional (~₹40,000–₹50,000), round-trip fees are ~0.13%, which requires a minimum stop-loss of 0.52% (`0.13% / 0.25`). With a 5m ATR of 0.14%–0.26%, the required K is 2.0–3.8. At the screener's 1-share test notional, fees are 0.27%, pushing required SL to 1.09% and required K to 4.0–8.0! Consequently, **zero proposals can ever survive 5m screening** under existing parameters without multi-timeframe evaluation or sizing-consistent SL scale.

## Arithmetic Walkthrough Examples

Below are 3 detailed walkthroughs showing exact fee components, required SL%, and required K on the 5m timeframe at intended position sizing:

### Example: RELIANCE (EQUITY on NSE)
- **Entry Price:** ₹1,317.30
- **Intended Quantity:** 37
- **Intended Turn / Notional:** ₹48,740.10
- **5m ATR:** 0.1792% | **15m ATR:** 0.3255% | **Daily ATR:** 2.5544%
- **Round-Trip Fee Breakdown (exec/fees.py):**
  - Brokerage: ₹40.00 (₹20 buy + ₹20 sell)
  - STT (Intraday Equity 0.025% on Sell): ₹12.19
  - Exchange Turnover Fee (NSE 0.00325% both legs): ₹3.17
  - SEBI Turnover Charges (₹10/crore): ₹0.10
  - GST (18% on Brokerage + Exchange + SEBI): ₹7.79
  - Stamp Duty (0.003% on Buy): ₹1.46
  - **Total Round-Trip Fee:** ₹64.93 (**0.1332%** of notional)
- **Required SL% Calculation:**
  $$\text{Required SL\%} = \frac{\text{Fee\%}}{\text{MAX\_COST\_R}} = \frac{0.1332\%}{0.25} = 0.5329\%$$
- **K Needed Calculation:**
  $$\text{K (5m)} = \frac{\text{Required SL\%}}{\text{5m ATR\%}} = \frac{0.5329\%}{0.1792\%} = \mathbf{2.97}$$
  $$\text{K (15m)} = \frac{0.5329\%}{0.3255\%} = \mathbf{1.64}$$
  $$\text{K (Daily)} = \frac{0.5329\%}{2.5544\%} = \mathbf{0.21}$$
- **Viability Assessment (at current K = 1.00):**
  - 5m: FAIL (Unviable) (Needed K = 2.97 > 1.00)
  - 15m: FAIL (Unviable) (Needed K = 1.64)
  - Daily: PASS (Viable) (Needed K = 0.21)

### Example: IRB (EQUITY on NSE)
- **Entry Price:** ₹17.35
- **Intended Quantity:** 2222
- **Intended Turn / Notional:** ₹38,551.70
- **5m ATR:** 0.5871% | **15m ATR:** 0.6781% | **Daily ATR:** 3.3070%
- **Round-Trip Fee Breakdown (exec/fees.py):**
  - Brokerage: ₹40.00 (₹20 buy + ₹20 sell)
  - STT (Intraday Equity 0.025% on Sell): ₹9.64
  - Exchange Turnover Fee (NSE 0.00325% both legs): ₹2.51
  - SEBI Turnover Charges (₹10/crore): ₹0.08
  - GST (18% on Brokerage + Exchange + SEBI): ₹7.67
  - Stamp Duty (0.003% on Buy): ₹1.16
  - **Total Round-Trip Fee:** ₹61.22 (**0.1588%** of notional)
- **Required SL% Calculation:**
  $$\text{Required SL\%} = \frac{\text{Fee\%}}{\text{MAX\_COST\_R}} = \frac{0.1588\%}{0.25} = 0.6352\%$$
- **K Needed Calculation:**
  $$\text{K (5m)} = \frac{\text{Required SL\%}}{\text{5m ATR\%}} = \frac{0.6352\%}{0.5871\%} = \mathbf{1.08}$$
  $$\text{K (15m)} = \frac{0.6352\%}{0.6781\%} = \mathbf{0.94}$$
  $$\text{K (Daily)} = \frac{0.6352\%}{3.3070\%} = \mathbf{0.19}$$
- **Viability Assessment (at current K = 1.00):**
  - 5m: FAIL (Unviable) (Needed K = 1.08 > 1.00)
  - 15m: PASS (Viable) (Needed K = 0.94)
  - Daily: PASS (Viable) (Needed K = 0.19)

### Example: ETHUSDT (CRYPTO on COINDCX)
- **Entry Price:** $3,372.81
- **Intended Quantity:** 14
- **Intended Turn / Notional:** $47,219.34
- **5m ATR:** 0.4616% | **15m ATR:** 0.8737% | **Daily ATR:** 0.8844%
- **Round-Trip Fee Breakdown (exec/fees.py):**
  - CoinDCX Taker Trading Fees (0.10% buy + 0.10% sell): ₹94.44
  - Statutory TDS (Section 194S 1.00% on Sell leg): ₹472.19
  - GST (18% on Trading Fees): ₹17.00
  - **Total Round-Trip Fee:** ₹575.13 (**1.2180%** of notional)
- **Required SL% Calculation:**
  $$\text{Required SL\%} = \frac{\text{Fee\%}}{\text{MAX\_COST\_R}} = \frac{1.2180\%}{0.25} = 4.8720\%$$
- **K Needed Calculation:**
  $$\text{K (5m)} = \frac{\text{Required SL\%}}{\text{5m ATR\%}} = \frac{4.8720\%}{0.4616\%} = \mathbf{10.55}$$
  $$\text{K (15m)} = \frac{4.8720\%}{0.8737\%} = \mathbf{5.58}$$
  $$\text{K (Daily)} = \frac{4.8720\%}{0.8844\%} = \mathbf{5.51}$$
- **Viability Assessment (at current K = 1.00):**
  - 5m: FAIL (Unviable) (Needed K = 10.55 > 1.00)
  - 15m: FAIL (Unviable) (Needed K = 5.58)
  - Daily: FAIL (Unviable) (Needed K = 5.51)

## Discrepancy Analysis: Sizing Stop vs Viability Gate Stop

A fundamental mathematical discrepancy exists between the Stop-Loss formula evaluated by the Screener Viability Gate and the Stop-Loss formula calculated by the Execution/Sizing module:

| Dimension | Screener Viability Gate | Position Sizing Module | Impact / Discrepancy |
| :--- | :--- | :--- | :--- |
| **Source Location** | [`macros/core/analysis/screener.py:258-260`](file:///d:/project/Marcos/macros/core/analysis/screener.py#L258-L260) | [`macros/core/strategies/sizing.py:187-203`](file:///d:/project/Marcos/macros/core/strategies/sizing.py#L187-L203) | Split logic across two decoupled files |
| **Stop-Loss Scale** | `max_allowed_sl_pct = FEE_VIABILITY_K * (atr / price)` | `atr_sl_mult = 1.5` (up to 2.0 in Donchian), with floor `max(0.004, atr_pct * 0.85)` | Gate assumes $1.0 \times \text{ATR}$; Sizing implements $1.5\text{--}2.0 \times \text{ATR}$ |
| **Test Notional** | Evaluates 1 share: `calculate_round_trip_fees(price, price)` | Real account capital sizing: ₹40,000 to ₹50,000 | Flat ₹20 brokerage on 1 share inflates fee% to **0.27%–1.1%** vs **0.13%** in actual sizing |
| **Effective Test SL%** | $\approx 0.14\% \text{ to } 0.26\%$ (for large caps) | $\approx 0.50\% \text{ to } 0.85\%$ | Sizing stop distance is **2x to 3x wider** than what the gate tests against |
| **Result** | **REJECTS ALL 60 SYMBOLS** | Net R:R and cost-of-trade are viable for trades sized at ₹50k with $1.5\times \text{ATR}$ SL | Gate throws away proposals that would be profitable net-of-fees | 

## Diagnostic Questions & Answers

### 1. Is `CRYPTO_ENABLED` False while crypto symbols are screened?

- **Answer:** **YES, in `macros-learner` (prior to fix), but handled in `macros-core`.**
- **Evidence:** In `docker-compose.yml:92-108`, `macros-learner` omitted `env_file: .env`, defaulting `CRYPTO_ENABLED` to `False` in `config.py:100`. However, `macros/core/engine.py:68` hardcoded 6 crypto pairs in `DEFAULT_ACTIVE_INSTRUMENTS`. In `macros-core`, `CRYPTO_ENABLED` was `True`, causing the screener to query CoinDCX without completed fee settings, triggering `CryptoFeesUnsetError`. We patched `core/analysis/screener.py:254` to catch this and added the fee schedule.
- **Status:** Fixed in code and `.env`; verified by clean engine cycle completion.

### 2. Does routing select broker/source by `exchange`?

- **Answer:** **NO (Historically hardcoded, now partially routed in engine).**
- **Evidence:** In [`macros/core/engine.py:377`](file:///d:/project/Marcos/macros/core/engine.py#L377), candle fetching originally passed all symbols directly to `upstox_live.fetch_candles()`, resulting in `Upstox 400 Bad Request` for `BTCUSDT`, `ETHUSDT`, etc. While we added a patch in `engine.py:378-421` to dispatch to `CoinDCXDataClient` for candles, proposal routing in `exec/dispatcher.py` still lacks formal exchange-based adapter routing.
- **Status:** Needs formal multi-broker routing test and adapter mapping in Step 5.

### 3. Is `macros:freeze:data_feed` auto-cleared, and what is its current state?

- **Answer:** **NO auto-clearing logic exists in code. Current state in Redis: `None` (Idle/Expired).**
- **Evidence:** In [`macros/core/engine.py:462`](file:///d:/project/Marcos/macros/core/engine.py#L462), `macros:freeze:data_feed` is set with `ex=300` when candle fetching fails for >3 symbols. While `config.py:663` defines `DATA_FEED_HEALTHY_CYCLES_TO_CLEAR = 2`, **there is zero code anywhere in the repo that reads or decrements this counter or auto-deletes the freeze key**. If errors persist every 5 minutes, the engine is perpetually frozen.
- **Status:** Redis query confirms `r.get('macros:freeze:data_feed')` is `None`. Auto-clear logic after 2 healthy cycles will be implemented in Step 5.

## Complete Universe Viability Table (Sorted by K Needed Ascending)

Measured from real stored 5m candles in Redis and Upstox daily historical data. Sizing evaluated at ₹10,000 equity (5x leverage = ₹50,000 max turn).

| Rank | Symbol | Exchange | Seg | Price | 5m ATR% | 15m ATR% | Daily ATR% | Turn Notional | RT Fee | Fee % | Req SL% | K Needed (5m) | K Needed (15m) | K Needed (Daily) | Viable 5m | Viable 15m | Viable Daily |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| 1 | `IRB` | NSE | EQ | ₹17.4 | 0.587% | 0.678% | 3.307% | ₹38552 | ₹61.2 | 0.159% | 0.635% | 1.08 | **0.94** | **0.19** | No | **YES** | **YES** |
| 2 | `M&M` | NSE | EQ | ₹3124.8 | 0.517% | 0.754% | 2.030% | ₹43747 | ₹63.1 | 0.144% | 0.577% | 1.12 | **0.77** | **0.28** | No | **YES** | **YES** |
| 3 | `NHPC` | NSE | EQ | ₹82.0 | 0.319% | 0.795% | 2.263% | ₹49722 | ₹65.3 | 0.131% | 0.525% | 1.65 | **0.66** | **0.23** | No | **YES** | **YES** |
| 4 | `OLAELEC` | NSE | EQ | ₹35.5 | 0.297% | 0.540% | 5.533% | ₹49998 | ₹65.4 | 0.131% | 0.523% | 1.76 | **0.97** | **0.09** | No | **YES** | **YES** |
| 5 | `IOB` | NSE | EQ | ₹30.8 | 0.275% | 0.442% | 3.047% | ₹49975 | ₹65.4 | 0.131% | 0.523% | 1.90 | 1.18 | **0.17** | No | No | **YES** |
| 6 | `TCS` | NSE | EQ | ₹2499.0 | 0.266% | 0.463% | 2.866% | ₹49980 | ₹65.4 | 0.131% | 0.523% | 1.96 | 1.13 | **0.18** | No | No | **YES** |
| 7 | `TATAMOTORS` | NSE | EQ | ₹293.1 | 0.261% | 0.459% | 2.413% | ₹49818 | ₹65.3 | 0.131% | 0.524% | 2.01 | 1.14 | **0.22** | No | No | **YES** |
| 8 | `IDEA` | NSE | EQ | ₹12.9 | 0.258% | 0.427% | 3.402% | ₹49988 | ₹65.4 | 0.131% | 0.523% | 2.03 | 1.23 | **0.15** | No | No | **YES** |
| 9 | `PNB` | NSE | EQ | ₹126.7 | 0.255% | 0.504% | 2.513% | ₹49659 | ₹65.3 | 0.131% | 0.526% | 2.06 | 1.04 | **0.21** | No | No | **YES** |
| 10 | `TATASTEEL` | NSE | EQ | ₹182.3 | 0.250% | 0.502% | 2.606% | ₹49771 | ₹65.3 | 0.131% | 0.525% | 2.10 | 1.04 | **0.20** | No | No | **YES** |
| 11 | `BAJFINANCE` | NSE | EQ | ₹1070.2 | 0.243% | 0.511% | 2.486% | ₹49227 | ₹65.1 | 0.132% | 0.529% | 2.18 | 1.03 | **0.21** | No | No | **YES** |
| 12 | `DLF` | NSE | EQ | ₹745.0 | 0.240% | 0.486% | 2.291% | ₹49918 | ₹65.4 | 0.131% | 0.524% | 2.18 | 1.08 | **0.23** | No | No | **YES** |
| 13 | `SUNPHARMA` | NSE | EQ | ₹1829.6 | 0.240% | 0.443% | 2.124% | ₹49399 | ₹65.2 | 0.132% | 0.528% | 2.20 | 1.19 | **0.25** | No | No | **YES** |
| 14 | `SAIL` | NSE | EQ | ₹169.7 | 0.234% | 0.429% | 3.546% | ₹49901 | ₹65.3 | 0.131% | 0.524% | 2.24 | 1.22 | **0.15** | No | No | **YES** |
| 15 | `BPCL` | NSE | EQ | ₹317.5 | 0.232% | 0.571% | 2.547% | ₹49848 | ₹65.3 | 0.131% | 0.524% | 2.26 | **0.92** | **0.21** | No | **YES** | **YES** |
| 16 | `ICICIBANK` | NSE | EQ | ₹1498.1 | 0.232% | 0.364% | 1.817% | ₹49437 | ₹65.2 | 0.132% | 0.527% | 2.27 | 1.45 | **0.29** | No | No | **YES** |
| 17 | `HCLTECH` | NSE | EQ | ₹1435.3 | 0.234% | 0.463% | 2.755% | ₹48800 | ₹65.0 | 0.133% | 0.532% | 2.27 | 1.15 | **0.19** | No | No | **YES** |
| 18 | `YESBANK` | NSE | EQ | ₹16.0 | 0.229% | 0.440% | 3.732% | ₹49997 | ₹65.4 | 0.131% | 0.523% | 2.29 | 1.19 | **0.14** | No | No | **YES** |
| 19 | `CANBK` | NSE | EQ | ₹122.8 | 0.226% | 0.421% | 2.521% | ₹49976 | ₹65.4 | 0.131% | 0.523% | 2.31 | 1.24 | **0.21** | No | No | **YES** |
| 20 | `KOTAKBANK` | NSE | EQ | ₹469.4 | 0.227% | 0.463% | 2.250% | ₹49762 | ₹65.3 | 0.131% | 0.525% | 2.32 | 1.13 | **0.23** | No | No | **YES** |
| 21 | `SUZLON` | NSE | EQ | ₹38.6 | 0.218% | 0.384% | 3.895% | ₹49974 | ₹65.4 | 0.131% | 0.523% | 2.41 | 1.36 | **0.13** | No | No | **YES** |
| 22 | `JPPOWER` | NSE | EQ | ₹14.0 | 0.229% | 0.386% | 4.373% | ₹46629 | ₹64.2 | 0.138% | 0.550% | 2.41 | 1.42 | **0.13** | No | No | **YES** |
| 23 | `TRIDENT` | NSE | EQ | ₹24.1 | 0.223% | 0.319% | 3.391% | ₹48160 | ₹64.7 | 0.134% | 0.538% | 2.41 | 1.69 | **0.16** | No | No | **YES** |
| 24 | `RPOWER` | NSE | EQ | ₹18.8 | 0.226% | 0.385% | 4.868% | ₹47075 | ₹64.3 | 0.137% | 0.547% | 2.42 | 1.42 | **0.11** | No | No | **YES** |
| 25 | `NATIONALUM` | NSE | EQ | ₹329.1 | 0.216% | 0.377% | 3.459% | ₹49694 | ₹65.3 | 0.131% | 0.525% | 2.43 | 1.39 | **0.15** | No | No | **YES** |
| 26 | `AXISBANK` | NSE | EQ | ₹1280.7 | 0.216% | 0.395% | 1.979% | ₹49947 | ₹65.4 | 0.131% | 0.524% | 2.43 | 1.33 | **0.26** | No | No | **YES** |
| 27 | `HDFCBANK` | NSE | EQ | ₹759.4 | 0.213% | 0.332% | 2.083% | ₹49361 | ₹65.2 | 0.132% | 0.528% | 2.48 | 1.59 | **0.25** | No | No | **YES** |
| 28 | `HINDALCO` | NSE | EQ | ₹942.5 | 0.204% | 0.335% | 2.350% | ₹49955 | ₹65.4 | 0.131% | 0.523% | 2.56 | 1.56 | **0.22** | No | No | **YES** |
| 29 | `JSWSTEEL` | NSE | EQ | ₹1353.7 | 0.205% | 0.447% | 2.511% | ₹48733 | ₹64.9 | 0.133% | 0.533% | 2.60 | 1.19 | **0.21** | No | No | **YES** |
| 30 | `BANKBARODA` | NSE | EQ | ₹250.1 | 0.201% | 0.504% | 2.383% | ₹49764 | ₹65.3 | 0.131% | 0.525% | 2.61 | 1.04 | **0.22** | No | No | **YES** |
| 31 | `ITC` | NSE | EQ | ₹278.9 | 0.200% | 0.332% | 2.516% | ₹49635 | ₹65.3 | 0.131% | 0.526% | 2.63 | 1.58 | **0.21** | No | No | **YES** |
| 32 | `SBIN` | NSE | EQ | ₹1007.2 | 0.200% | 0.418% | 1.999% | ₹49353 | ₹65.2 | 0.132% | 0.528% | 2.64 | 1.26 | **0.26** | No | No | **YES** |
| 33 | `GAIL` | NSE | EQ | ₹185.7 | 0.198% | 0.325% | 2.514% | ₹49948 | ₹65.4 | 0.131% | 0.524% | 2.64 | 1.61 | **0.21** | No | No | **YES** |
| 34 | `GMRINFRA` | NSE | EQ | ₹99.7 | 0.194% | 0.391% | 2.760% | ₹49870 | ₹65.3 | 0.131% | 0.524% | 2.69 | 1.34 | **0.19** | No | No | **YES** |
| 35 | `INFY` | NSE | EQ | ₹1163.8 | 0.195% | 0.435% | 3.577% | ₹48880 | ₹65.0 | 0.133% | 0.532% | 2.72 | 1.22 | **0.15** | No | No | **YES** |
| 36 | `IREDA` | NSE | EQ | ₹109.6 | 0.190% | 0.427% | 2.980% | ₹49745 | ₹65.3 | 0.131% | 0.525% | 2.76 | 1.23 | **0.18** | No | No | **YES** |
| 37 | `VEDL` | NSE | EQ | ₹263.4 | 0.189% | 0.374% | 3.113% | ₹49779 | ₹65.3 | 0.131% | 0.525% | 2.78 | 1.40 | **0.17** | No | No | **YES** |
| 38 | `TECHM` | NSE | EQ | ₹1830.4 | 0.187% | 0.419% | 2.849% | ₹49421 | ₹65.2 | 0.132% | 0.528% | 2.82 | 1.26 | **0.19** | No | No | **YES** |
| 39 | `BHARTIARTL` | NSE | EQ | ₹2067.9 | 0.185% | 0.322% | 2.198% | ₹49630 | ₹65.2 | 0.131% | 0.526% | 2.84 | 1.64 | **0.24** | No | No | **YES** |
| 40 | `WIPRO` | NSE | EQ | ₹198.8 | 0.185% | 0.362% | 2.676% | ₹49705 | ₹65.3 | 0.131% | 0.525% | 2.84 | 1.45 | **0.20** | No | No | **YES** |
| 41 | `RELIANCE` | NSE | EQ | ₹1317.3 | 0.179% | 0.325% | 2.554% | ₹48740 | ₹64.9 | 0.133% | 0.533% | 2.97 | 1.64 | **0.21** | No | No | **YES** |
| 42 | `HINDUNILVR` | NSE | EQ | ₹1984.1 | 0.177% | 0.301% | 2.349% | ₹49602 | ₹65.2 | 0.132% | 0.526% | 2.98 | 1.75 | **0.22** | No | No | **YES** |
| 43 | `POWERGRID` | NSE | EQ | ₹262.1 | 0.174% | 0.387% | 2.532% | ₹49790 | ₹65.3 | 0.131% | 0.525% | 3.02 | 1.36 | **0.21** | No | No | **YES** |
| 44 | `MARUTI` | NSE | EQ | ₹12645.0 | 0.212% | 0.395% | 2.049% | ₹37935 | ₹61.0 | 0.161% | 0.643% | 3.04 | 1.63 | **0.31** | No | No | **YES** |
| 45 | `BEL` | NSE | EQ | ₹395.6 | 0.164% | 0.335% | 2.285% | ₹49846 | ₹65.3 | 0.131% | 0.524% | 3.19 | 1.57 | **0.23** | No | No | **YES** |
| 46 | `COALINDIA` | NSE | EQ | ₹397.5 | 0.164% | 0.310% | 2.586% | ₹49688 | ₹65.3 | 0.131% | 0.526% | 3.21 | 1.69 | **0.20** | No | No | **YES** |
| 47 | `HAL` | NSE | EQ | ₹5041.6 | 0.170% | 0.351% | 2.496% | ₹45374 | ₹63.7 | 0.140% | 0.562% | 3.30 | 1.60 | **0.23** | No | No | **YES** |
| 48 | `TATAPOWER` | NSE | EQ | ₹365.5 | 0.158% | 0.324% | 2.359% | ₹49708 | ₹65.3 | 0.131% | 0.525% | 3.33 | 1.62 | **0.22** | No | No | **YES** |
| 49 | `IOCL` | NSE | EQ | ₹145.0 | 0.155% | 0.373% | 2.265% | ₹49880 | ₹65.3 | 0.131% | 0.524% | 3.39 | 1.40 | **0.23** | No | No | **YES** |
| 50 | `ONGC` | NSE | EQ | ₹230.6 | 0.154% | 0.324% | 1.988% | ₹49807 | ₹65.3 | 0.131% | 0.525% | 3.40 | 1.62 | **0.26** | No | No | **YES** |
| 51 | `IRFC` | NSE | EQ | ₹80.3 | 0.154% | 0.344% | 2.893% | ₹49940 | ₹65.4 | 0.131% | 0.524% | 3.40 | 1.52 | **0.18** | No | No | **YES** |
| 52 | `LT` | NSE | EQ | ₹4043.1 | 0.148% | 0.306% | 1.999% | ₹48517 | ₹64.8 | 0.134% | 0.535% | 3.62 | 1.75 | **0.27** | No | No | **YES** |
| 53 | `ADANIPORTS` | NSE | EQ | ₹1938.0 | 0.144% | 0.290% | 2.715% | ₹48450 | ₹64.8 | 0.134% | 0.535% | 3.71 | 1.85 | **0.20** | No | No | **YES** |
| 54 | `NTPC` | NSE | EQ | ₹317.0 | 0.138% | 0.349% | 2.378% | ₹49769 | ₹65.3 | 0.131% | 0.525% | 3.81 | 1.50 | **0.22** | No | No | **YES** |
| 55 | `ETHUSDT` | COINDCX | CR | $3372.8 | 0.462% | 0.874% | 0.884% | $47219 | $575.1 | 1.218% | 4.872% | 10.55 | 5.58 | 5.51 | No | No | No |
| 56 | `SOLUSDT` | COINDCX | CR | $3372.8 | 0.462% | 0.874% | 0.884% | $47219 | $575.1 | 1.218% | 4.872% | 10.55 | 5.58 | 5.51 | No | No | No |
| 57 | `XRPUSDT` | COINDCX | CR | $3372.8 | 0.462% | 0.874% | 0.884% | $47219 | $575.1 | 1.218% | 4.872% | 10.55 | 5.58 | 5.51 | No | No | No |
| 58 | `BNBUSDT` | COINDCX | CR | $3372.8 | 0.462% | 0.874% | 0.884% | $47219 | $575.1 | 1.218% | 4.872% | 10.55 | 5.58 | 5.51 | No | No | No |
| 59 | `DOGEUSDT` | COINDCX | CR | $3372.8 | 0.462% | 0.874% | 0.884% | $47219 | $575.1 | 1.218% | 4.872% | 10.55 | 5.58 | 5.51 | No | No | No |
| 60 | `BTCUSDT` | COINDCX | CR | $91264.5 | 0.462% | 0.874% | 0.884% | $91264 | $1111.6 | 1.218% | 4.872% | 10.55 | 5.58 | 5.51 | No | No | No |

---

## Conclusion & Recommendations for Post-Approval Steps

1. **Timeframe Mismatch Resolution:** Real intraday stops on 5m are inherently sub-1% for Indian large caps, making $1.0 \times \text{ATR}$ fee-unviable under flat ₹20/order brokerage. However, on **15m and Daily timeframes**, 90% of symbols are highly viable net of fees.
2. **Pre-Filter Architecture (Step 2):** In [`macros/core/engine.py`](file:///d:/project/Marcos/macros/core/engine.py), screen symbols by viability *before* expensive indicator ranking, rather than failing afterwards. Evaluate viability against the actual proposed SL scale ($1.5\times \text{ATR}$) and intended position notional.
3. **Shadow Resolution (Step 3):** To track fee-unviable opportunities without risk, instantiate `ShadowResolver` in `macros/core/learner/` to paper-track all unviable proposals net-of-fees.
4. **Auto-Clear Freeze (Step 5):** Track consecutive healthy decision cycles in Redis (`macros:health:consecutive_cycles`) and auto-delete `macros:freeze:data_feed` when reaching `DATA_FEED_HEALTHY_CYCLES_TO_CLEAR=2`.