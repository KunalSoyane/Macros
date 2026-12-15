"""
Item 5 audit: BEL 123 shares @ 403.40, intraday.
Compute fee breakdown and cost_R for stop_pct in [0.4, 0.8, 1.2, 2.0]%.
Equity = 10000, risk_pct = 2%, risk_total = 200.
Also compute min equity at which 0.4% stop passes (cost_R <= 0.25).
"""
import sys
sys.path.insert(0, '/app')
import math
from exec.fees import calculate_round_trip_fees

ENTRY = 403.40
QTY_FIXED = 123
EQUITY = 10000.0
RISK_PCT = 0.02
RISK_TOTAL = EQUITY * RISK_PCT  # 200
MAX_COST_R = 0.25
PROFILE = "equity_intraday"

# --- Fee breakdown for the fixed 123-share scenario ---
buy_turnover = ENTRY * QTY_FIXED
sell_turnover = ENTRY * QTY_FIXED
fb = calculate_round_trip_fees(buy_turnover, sell_turnover, PROFILE)

print("=" * 60)
print(f"BEL intraday: {QTY_FIXED} shares @ ₹{ENTRY}")
print(f"Buy turnover : ₹{buy_turnover:.2f}")
print(f"Sell turnover: ₹{sell_turnover:.2f}")
print("-" * 60)
print(f"Brokerage    : ₹{fb.brokerage:.4f}")
print(f"STT          : ₹{fb.stt:.4f}")
print(f"Exchange     : ₹{fb.exchange_charges:.4f}")
print(f"SEBI         : ₹{fb.sebi_charges:.4f}")
print(f"GST          : ₹{fb.gst:.4f}")
print(f"Stamp duty   : ₹{fb.stamp_duty:.4f}")
print(f"DP charges   : ₹{fb.dp_charges:.4f}")
print(f"TOTAL FEE    : ₹{fb.total_fee:.4f}")
print("=" * 60)

# --- cost_R table: for each stop_pct, risk-sized position ---
print("\ncost_R table (equity=10000, risk_pct=2%, risk_total=200):")
print(f"{'stop_pct':>10} {'risk/share':>12} {'qty':>6} {'buy_TO':>12} {'total_fee':>12} {'cost_R':>10} {'pass':>6}")
print("-" * 70)

for stop_pct in [0.4, 0.8, 1.2, 2.0]:
    risk_per_share = ENTRY * stop_pct / 100.0
    qty = int(RISK_TOTAL / risk_per_share)  # floor
    if qty < 1:
        qty = 1
    buy_to = ENTRY * qty
    sell_to = ENTRY * qty
    fee = calculate_round_trip_fees(buy_to, sell_to, PROFILE)
    cost_R = fee.total_fee / RISK_TOTAL
    passed = cost_R <= MAX_COST_R
    print(f"{stop_pct:>9.1f}% {risk_per_share:>12.4f} {qty:>6} {buy_to:>12.2f} {fee.total_fee:>12.4f} {cost_R:>10.4f} {str(passed):>6}")

print("=" * 70)

# --- Min equity at which 0.4% stop passes ---
# stop_pct=0.4%: risk_per_share = ENTRY * 0.004 = 1.6136
# qty(E) = floor((E * 0.02) / risk_per_share)
# fee(qty) = calculate_round_trip_fees(ENTRY*qty, ENTRY*qty)
# cost_R = fee / (E * 0.02) <= 0.25
# Need E * 0.02 >= fee(qty(E)) / 0.25
# Binary search
print("\nSearching min equity for 0.4% stop to pass (cost_R <= 0.25)...")
stop_pct = 0.4
risk_per_share = ENTRY * stop_pct / 100.0  # 1.6136

lo, hi = 1000.0, 10_000_000.0
for _ in range(60):
    mid = (lo + hi) / 2.0
    risk = mid * RISK_PCT
    qty = int(risk / risk_per_share)
    if qty < 1:
        qty = 1
    buy_to = ENTRY * qty
    fee = calculate_round_trip_fees(buy_to, buy_to, PROFILE)
    cost_r = fee.total_fee / risk
    if cost_r <= MAX_COST_R:
        hi = mid
    else:
        lo = mid

# Verify at hi
risk = hi * RISK_PCT
qty = int(risk / risk_per_share)
buy_to = ENTRY * qty
fee = calculate_round_trip_fees(buy_to, buy_to, PROFILE)
cost_r = fee.total_fee / risk
print(f"Min equity : ₹{hi:.2f}")
print(f"  risk     : ₹{risk:.2f}")
print(f"  qty      : {qty}")
print(f"  total_fee: ₹{fee.total_fee:.4f}")
print(f"  cost_R   : {cost_r:.4f}  (threshold: {MAX_COST_R})")
print(f"  passes   : {cost_r <= MAX_COST_R}")
