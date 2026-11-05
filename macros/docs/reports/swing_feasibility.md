# Feasibility Assessment: Multiday Equity Delivery (CNC Swing Trading)

## 1. Executive Summary

- **Status**: Structurally **UNVIABLE** under the current baseline paper capital of **₹10,000** (₹200 risk per trade at 2.0%).
- **Primary Root Cause**: Flat delivery overhead of **₹70.80** (₹40 round-trip brokerage + ₹20 CDSL DP fee + 18% GST) consumes **0.354R** by itself on a ₹200 risk budget, strictly exceeding `MAX_COST_R = 0.25` before any variable taxes (STT 0.2%, stamp duty 0.015%, exchange charges) are added.
- **Minimum Viable Account Equity**: **₹18,400 – ₹23,600** (depending on symbol ATR% and volatility branch).

---

## 2. Fee Structure for Equity Delivery (CNC)

Per [`macros/exec/fees.py`](file:///d:/project/Marcos/macros/exec/fees.py#L130-L162), delivery transactions incur:

| Component | Rate | Legs Charged | Base | Fixed / Variable |
| :--- | :--- | :--- | :--- | :--- |
| **Brokerage** | ₹20 per executed order | Buy & Sell | Flat | Fixed (₹40.00) |
| **DP Charges (CDSL)** | ₹20 flat | Sell leg only | Flat | Fixed (₹20.00) |
| **GST** | 18% | Buy & Sell | Brokerage + Exchange + SEBI + DP | Fixed sub-floor ₹10.80 |
| **STT / CTT** | 0.10% | Buy & Sell | Turnover (0.20% total) | Variable |
| **Exchange Charges (NSE)** | 0.00345% | Buy & Sell | Turnover (0.0069% total) | Variable |
| **Stamp Duty** | 0.015% | Buy leg only | Buy turnover | Variable |
| **SEBI Turnover Fee** | 0.0001% (₹10 / crore) | Buy & Sell | Turnover | Variable |

### Fixed Floor Breakdown
$$\text{Fixed Overhead} = \text{Brokerage (₹40)} + \text{DP (₹20)} + \text{GST (18\% of ₹60 = ₹10.80)} = \mathbf{₹70.80}$$

---

## 3. Real Daily Stop Mapping & Arithmetic

Under daily timeframe swing trading:
- Stop formula: [`compute_stop_pct()`](file:///d:/project/Marcos/macros/core/strategies/sizing.py)
- For high-volatility or multiday swing candidates ($\text{ATR}\% > 2.0\%$):
  $$\text{sl\_pct} = \min(3.5\%, \text{ATR}\% \times 1.2) \approx 2.0\% - 3.5\%$$

### Case Analysis at Baseline (Equity = ₹10,000, 1R = ₹200)

Using the maximum allowable stop ($\text{sl\_pct} = 3.5\%$):
1. **Intended Risk Budget**: $1\text{R} = 2.0\% \times ₹10,000 = ₹200.00$
2. **Risk-Capped Notional**:
   $$\text{Notional} = \frac{1\text{R}}{\text{sl\_pct}} = \frac{₹200.00}{0.035} \approx ₹5,714.28$$
3. **Variable Charges**:
   - STT (0.20% round-trip): $0.002 \times ₹5,714.28 = ₹11.43$
   - Exchange charges ($0.0069\%$ total): $0.000069 \times ₹5,714.28 = ₹0.39$
   - Stamp duty ($0.015\%$ buy leg): $0.00015 \times ₹5,714.28 = ₹0.86$
   - SEBI fee: $₹0.01$
   - GST on variable exchange/SEBI fees: $0.18 \times (₹0.39 + ₹0.01) = ₹0.07$
   - **Total Variable Fees** $\approx ₹12.76$
4. **Total Round-Trip Delivery Fees**:
   $$\text{Total Fees} = \text{Fixed (₹70.80)} + \text{Variable (₹12.76)} = \mathbf{₹83.56}$$
5. **Fee Cost in R**:
   $$\text{fee\_R} = \frac{₹83.56}{₹200.00} = \mathbf{0.418\text{R}} > \text{MAX\_COST\_R} (0.25\text{R})$$

---

## 4. Minimum Capital Requirement for Viability

To satisfy $\text{fee\_R} \le 0.25\text{R}$ where $1\text{R} = 0.02 \times E$:

$$\frac{\text{Fixed Fees} + \text{Variable Fee Rate} \times \text{Notional}}{0.02 \times E} \le 0.25$$

Substituting $\text{Notional} = \frac{0.02 \times E}{\text{sl\_pct}}$:

$$\frac{70.80 + 0.00223 \times \left(\frac{0.02 \times E}{\text{sl\_pct}}\right)}{0.02 \times E} \le 0.25$$

For $\text{sl\_pct} = 3.5\%$:
$$70.80 \le E \times \left(0.005 - \frac{0.00223 \times 0.02}{0.035}\right) = E \times (0.005 - 0.001274) = E \times 0.003726$$
$$E \ge \frac{70.80}{0.003726} \approx \mathbf{₹19,001}$$

For tighter swing stops ($\text{sl\_pct} = 2.0\%$):
$$70.80 \le E \times \left(0.005 - \frac{0.00223 \times 0.02}{0.02}\right) = E \times (0.005 - 0.00223) = E \times 0.00277$$
$$E \ge \frac{70.80}{0.00277} \approx \mathbf{₹25,560}$$

---

## 5. Conclusion & Architecture Recommendation

1. **Keep `MULTIDAY_ENABLED=false`** while trading capital remains at ₹10,000.
2. If multiday swing delivery is enabled in a future phase, equity must be scaled to at least **₹25,000** (or minimum ₹20,000) to keep transaction friction below the mandatory `MAX_COST_R = 0.25` ceiling.

