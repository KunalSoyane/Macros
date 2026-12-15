"""
core/strategies/sizing.py — ATR-based TP/SL calculation and position sizing.

Implements:
  - compute_sl_tp(): derive stop-loss and take-profit from ATR multiples
  - size_proposal(): compute lot quantity from risk budget and product notional caps
  - wilson_score_lower_bound(): 95% Wilson score interval lower bound
  - calculate_kelly_fraction(): Kelly fraction accounting for payoff ratio and cost
  - calculate_risk_budget(): Wilson-Kelly risk sizing with under-20 prior
  - check_sector_budget(): enforce same-sector correlated-risk budget

All parameters have defaults from config; the learner can adjust the ATR
multipliers within PARAM_BOUNDS without touching this file.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

try:
    from config import settings
except ImportError:
    try:
        from macros.config import settings
    except ImportError:
        settings = None

logger = logging.getLogger(__name__)


@dataclass
class SizingResult:
    entry_price: float
    sl: float
    tp: float
    requested_qty: int
    risk_per_share: float
    risk_inr: float
    risk_pct: float         # as % of equity
    rejection_reason: str | None = None
    notional: float = 0.0
    effective_p: float | None = None
    kelly_f: float | None = None


@dataclass(frozen=True)
class SizeResult:
    """Dataclass holding the output of unified risk-capped position sizing and fee-R calculation."""
    stop_pct: float
    qty: int
    notional: float
    actual_risk_inr: float
    fees: float
    fee_R: float
    branch: str


def compute_stop_pct(atr: float, price: float, atr_sl_mult: float = 1.5) -> float:
    """
    Compute stop-loss percentage as a fraction (e.g. 0.006 for 0.6%)
    from price and ATR(14) using the live 3-branch volatility formula:
    - Low volatility (ATR% < 0.8%): max(0.006, atr_pct * 0.85)
    - Medium volatility (0.8% <= ATR% <= 2.0%): (atr * atr_sl_mult) / price (default 1.5x)
    - High volatility (ATR% > 2.0%): min(price * 0.035, atr * max(1.2, atr_sl_mult)) / price
    """
    if price <= 0.0 or atr <= 0.0:
        return 0.006
    atr_pct = atr / price
    if atr_pct < 0.008:
        return max(0.006, atr_pct * 0.85)
    elif atr_pct <= 0.020:
        return (atr * atr_sl_mult) / price
    else:
        return min(price * 0.035, atr * max(1.2, atr_sl_mult)) / price


def get_volatility_branch(atr: float, price: float) -> str:
    """Return volatility branch identifier: 'low_vol', 'med_vol', or 'high_vol'."""
    if price <= 0.0:
        return "low_vol"
    atr_pct = atr / price
    if atr_pct < 0.008:
        return "low_vol"
    elif atr_pct <= 0.020:
        return "med_vol"
    return "high_vol"


def size_position(
    price: float,
    atr: float,
    equity: float,
    product: str = "equity_intraday",
    max_risk_pct: float = 2.0,
    max_leverage: float = 5.0,
    lot_size: int = 1,
    atr_sl_mult: float = 1.5,
    slippage_pct: float = 0.0,
) -> SizeResult:
    """
    Unified position sizing and fee-R calculation used by both screener gate and sizing.
    Calculates the risk-capped position size, worst-case fill/slippage, round-trip fees,
    and fee_R (fees / actual_risk_inr).

    Formula:
      - stop_pct = compute_stop_pct(atr, price, atr_sl_mult)
      - risk_budget_inr = equity * (max_risk_pct / 100)
      - risk_per_share = stop_pct * price (with optional slippage)
      - qty = min(floor(risk_budget_inr / risk_per_share), floor(equity * leverage / price)) // lot * lot
      - actual_risk = qty * risk_per_share
      - notional = qty * price
      - fees = calculate_round_trip_fees(notional, notional, product=product).total_fee
      - fee_R = fees / actual_risk
    """
    if price <= 0.0 or atr <= 0.0 or equity <= 0.0:
        return SizeResult(
            stop_pct=0.004,
            qty=0,
            notional=0.0,
            actual_risk_inr=0.0,
            fees=0.0,
            fee_R=float("inf"),
            branch="low_vol",
        )

    stop_pct = compute_stop_pct(atr, price, atr_sl_mult)
    branch = get_volatility_branch(atr, price)

    risk_inr = equity * (max_risk_pct / 100.0)

    if slippage_pct > 0.0:
        worst_entry = price * (1.0 + slippage_pct)
        sl_price = price * (1.0 - stop_pct)
        risk_per_share = max(0.001, worst_entry - sl_price)
    else:
        risk_per_share = stop_pct * price

    if risk_per_share <= 0:
        return SizeResult(
            stop_pct=stop_pct,
            qty=0,
            notional=0.0,
            actual_risk_inr=0.0,
            fees=0.0,
            fee_R=float("inf"),
            branch=branch,
        )

    max_qty_by_risk = math.floor(risk_inr / risk_per_share)

    # Leverage caps
    if product in ("equity_delivery", "delivery", "cnc"):
        max_notional = equity * 1.0
    elif product == "crypto":
        eff_crypto_lev = min(max_leverage, getattr(settings, "CRYPTO_MAX_LEVERAGE", 5.0) if settings else 5.0)
        max_notional = equity * eff_crypto_lev
    else:
        max_notional = equity * max_leverage

    max_qty_by_leverage = math.floor(max_notional / price)
    raw_qty = min(max_qty_by_risk, max_qty_by_leverage)

    effective_lot = lot_size if lot_size >= 1 else 1
    qty = (raw_qty // effective_lot) * effective_lot

    if qty < 1:
        return SizeResult(
            stop_pct=stop_pct,
            qty=0,
            notional=0.0,
            actual_risk_inr=0.0,
            fees=0.0,
            fee_R=float("inf"),
            branch=branch,
        )

    notional = round(qty * price, 2)
    actual_risk = round(qty * risk_per_share, 2)

    from exec.fees import calculate_round_trip_fees
    fee_breakdown = calculate_round_trip_fees(notional, notional, product=product)
    fees = float(fee_breakdown.total_fee)
    fee_R = round(fees / actual_risk, 4) if actual_risk > 0 else float("inf")

    return SizeResult(
        stop_pct=stop_pct,
        qty=qty,
        notional=notional,
        actual_risk_inr=actual_risk,
        fees=fees,
        fee_R=fee_R,
        branch=branch,
    )


def wilson_score_lower_bound(wins: int, total: int, z: float = 1.95996) -> float:
    """
    Wilson score interval 95% lower bound for binomial proportion.

    Formula:
        p_low = (p_hat + z^2/(2n) - z * sqrt(p_hat*(1 - p_hat)/n + z^2/(4n^2))) / (1 + z^2/n)

    Clamped to [0.0, 1.0]. Returns 0.0 if total <= 0.
    """
    if total <= 0:
        return 0.0
    w = max(0, min(wins, total))
    p_hat = w / total
    z2 = z * z
    denom = 1.0 + z2 / total
    center = p_hat + z2 / (2.0 * total)
    variance_term = (p_hat * (1.0 - p_hat) / total) + (z2 / (4.0 * total * total))
    spread = z * math.sqrt(max(0.0, variance_term))
    lower = (center - spread) / denom
    return max(0.0, min(1.0, lower))


def calculate_kelly_fraction(p: float, rr: float = 2.0, c: float = 0.25) -> float:
    """
    Compute Kelly fraction f = p - (1 - p) / b, where payoff ratio b = (RR - c) / (1 + c).

    Args:
        p:  Estimated win rate (e.g. Wilson 95% lower bound).
        rr: Reward-to-Risk ratio (e.g. 2.0).
        c:  Transaction cost expressed in R units (e.g. 0.25).

    Returns:
        Kelly fraction f >= 0.0 (returns 0.0 if non-positive edge or b <= 0).
    """
    if 1.0 + c <= 0:
        return 0.0
    b = (rr - c) / (1.0 + c)
    if b <= 0:
        return 0.0
    f = p - (1.0 - p) / b
    return max(0.0, f)


def calculate_risk_budget(
    equity: float,
    max_risk_pct: float | None = None,
    trade_history_wins: int | None = None,
    trade_history_total: int | None = None,
    rr: float = 2.0,
    cost_r: float = 0.25,
) -> tuple[float, float, float]:
    """
    Compute risk budget r in currency using Wilson-Kelly.

    Under 20 trades:
        prior p = 0.40, r = 1% of equity.
    At or above 20 trades:
        p = Wilson lower bound (95%) of rolling last-50 trades per strategy.
        b = (RR - c) / (1 + c)
        f = p - (1 - p) / b
        r = equity * min(MAX_RISK_PER_TRADE_PCT, 0.25 * Kelly)

    Returns:
        (r, p, kelly_f)
    """
    if equity <= 0:
        return 0.0, 0.0, 0.0

    effective_max_pct = max_risk_pct if max_risk_pct is not None else (
        getattr(settings, "MAX_RISK_PER_TRADE_PCT", 2.0) if settings is not None else 2.0
    )

    if trade_history_total is None or trade_history_total < 20:
        p = 0.40
        # Under 20 trades: prior p = 0.40, r = 1% of equity
        r = equity * 0.01
        kelly_f = calculate_kelly_fraction(p, rr, cost_r)
        return r, p, kelly_f

    # Rolling last-50 trades
    n = min(trade_history_total, 50)
    w = trade_history_wins if trade_history_wins is not None else 0
    w = max(0, min(w, n))

    p = wilson_score_lower_bound(w, n)
    kelly_f = calculate_kelly_fraction(p, rr, cost_r)

    if kelly_f <= 0.0:
        return 0.0, p, 0.0

    quarter_kelly = 0.25 * kelly_f
    max_fraction = effective_max_pct / 100.0
    r = equity * min(max_fraction, quarter_kelly)
    return r, p, kelly_f


def compute_sl_tp(
    side: str,
    entry_price: float,
    atr: float,
    atr_sl_mult: float = 1.5,
    atr_tp_mult: float = 3.0,
    dynamic_adaptive: bool = True,
    min_rr_ratio: float = 2.0,
) -> tuple[float, float]:
    """
    Compute stop-loss and take-profit from ATR and volatility profile.

    Dynamically adapts TP and SL percentages to the stock's actual volatility:
    - Low volatility stocks (ATR% < 0.8%): Tightens SL (~0.4% - 0.6%) and sets achievable
      intraday TP (~0.8% - 1.4%), avoiding unattainable profit targets.
    - Medium volatility stocks (0.8% <= ATR% <= 2.0%): Standard SL (~1.0% - 1.8%)
      and TP (~2.0% - 4.0%).
    - High volatility stocks (ATR% > 2.0%): Wider SL (~2.0% - 3.5%) to avoid noise stop-outs,
      with large runner TP (~4.5% - 8.0%) for maximum profitability.
    - Always enforces Reward:Risk >= min_rr_ratio (default 2.0) and minimum profit floor (>= 0.8%).

    Args:
        side:             'BUY' or 'SELL'
        entry_price:      current price
        atr:              ATR(14) value for the symbol
        atr_sl_mult:      SL base multiplier (default 1.5)
        atr_tp_mult:      TP base multiplier (default 3.0)
        dynamic_adaptive: when True, adapts SL/TP distances to stock's relative volatility
        min_rr_ratio:     minimum Reward-to-Risk ratio (default 2.0)

    Returns:
        (sl, tp) prices rounded to 2 decimal places
    """
    if side not in ("BUY", "SELL"):
        raise ValueError(f"compute_sl_tp: side must be 'BUY' or 'SELL', got {side!r}")

    if entry_price <= 0:
        return 0.0, 0.0

    if not dynamic_adaptive or atr <= 0:
        sl_dist = atr_sl_mult * atr
        tp_dist = atr_tp_mult * atr
    else:
        atr_pct = atr / entry_price  # e.g., 0.005 for 0.5%, 0.02 for 2.0%

        if atr_pct < 0.008:
            # Low volatility (calm large-caps moving ~0.4% - 0.7% daily)
            sl_pct = compute_stop_pct(atr, entry_price, atr_sl_mult)
            tp_pct = max(0.009, sl_pct * 2.2)
            sl_dist = entry_price * sl_pct
            tp_dist = entry_price * tp_pct
        elif atr_pct <= 0.020:
            # Medium volatility (0.8% - 2.0% daily range)
            sl_dist = entry_price * compute_stop_pct(atr, entry_price, atr_sl_mult)
            tp_dist = max(atr * atr_tp_mult, sl_dist * min_rr_ratio)
        else:
            # High volatility (> 2.0% daily range, e.g. momentum stocks, crypto)
            sl_dist = entry_price * compute_stop_pct(atr, entry_price, atr_sl_mult)
            tp_dist = max(sl_dist * 2.3, atr * atr_tp_mult)

        # Enforce minimum profit floor to guarantee net profitability after fees
        tp_dist = max(tp_dist, entry_price * 0.008)
        # Enforce minimum Reward:Risk ratio >= min_rr_ratio
        if tp_dist < sl_dist * min_rr_ratio:
            tp_dist = sl_dist * min_rr_ratio

    # ── B2: Fee-floor widening REMOVED ─────────────────────────────────────
    # The old code widened SL to ensure round-trip fees < MAX_COST_R of 1R.
    # This distorted RR (audit showed 1.88 instead of 2.0) and caused targets
    # to be unreachable. Fee viability is now enforced as a REJECTION gate in
    # the allocator (edge_below_cost filter) rather than silently widening the
    # stop. This preserves the intended RR ratio and guarantees RR >= min_rr_ratio.

    if side == "BUY":
        sl = round(entry_price - sl_dist, 2)
        tp = round(entry_price + tp_dist, 2)
    else:
        sl = round(entry_price + sl_dist, 2)
        tp = round(entry_price - tp_dist, 2)

    return sl, tp


def derive_dynamic_sl_tp(
    entry_price: float,
    side: str = "BUY",
    symbol: str = "",
    estimated_volatility_pct: float | None = None,
) -> tuple[float, float]:
    """
    Fallback dynamic SL and TP estimation when full 14-period ATR is unavailable.

    Uses asset class and estimated volatility to calculate profitable, risk-managed levels.
    """
    sym = (symbol or "").upper()
    is_crypto = "USDT" in sym or "BTC" in sym or "ETH" in sym or "SOL" in sym

    if estimated_volatility_pct is not None:
        vol = max(0.004, float(estimated_volatility_pct))
    elif is_crypto:
        vol = 0.035  # ~3.5% crypto baseline volatility
    elif any(k in sym for k in ("HDFCBANK", "TCS", "INFY", "HINDUNILVR", "ITC")):
        vol = 0.006  # ~0.6% calm bluechip volatility
    else:
        vol = 0.015  # ~1.5% standard equity volatility

    pseudo_atr = entry_price * vol
    return compute_sl_tp(
        side=side,
        entry_price=entry_price,
        atr=pseudo_atr,
        dynamic_adaptive=True,
    )


def size_proposal(
    side: str,
    entry_price: float,
    sl: float,
    equity: float,
    max_risk_pct: float | None = None,
    lot_size: int = 1,
    max_leverage: float = 5.0,
    *,
    product: str = "equity_intraday",
    crypto_max_leverage: float | None = None,
    min_crypto_lot: float = 1.0,
    rr: float = 2.0,
    cost_r: float = 0.25,
    trade_history_wins: int | None = None,
    trade_history_total: int | None = None,
    risk_inr: float | None = None,
    slippage_pct: float = 0.0,
) -> SizingResult:
    """
    Compute requested lot quantity that fits within the risk budget and notional limits.

    Formula:
      - qty = floor(r / (price * stop_pct)) = floor(r / |entry - sl|)
      - Notional caps:
          * equity_intraday <= MAX_LEVERAGE * equity
          * equity_delivery <= equity
          * crypto <= min(MAX_LEVERAGE, CRYPTO_MAX_LEVERAGE) * equity
      - r = equity * min(MAX_RISK_PER_TRADE_PCT, 0.25 * Kelly)
          Kelly f = p - (1 - p)/b, b = (RR - c)/(1 + c)
          p = Wilson lower bound (95%) of rolling last-50-trade win rate.
          Under 20 trades: prior p = 0.40, r = 1% of equity.
      - qty < 1 (or below crypto min lot / lot_size) -> reject 'size_below_min'.

    Backwards compatibility:
      If trade_history_total and risk_inr are omitted, legacy risk budget
      r = equity * max_risk_pct / 100 is used.
    """
    if slippage_pct > 0.0:
        if side.upper() == "BUY":
            worst_entry = entry_price * (1.0 + slippage_pct)
            risk_per_share = max(0.001, worst_entry - sl)
        else:
            worst_entry = entry_price * (1.0 - slippage_pct)
            risk_per_share = max(0.001, sl - worst_entry)
    else:
        risk_per_share = abs(entry_price - sl)
    effective_crypto_leverage = crypto_max_leverage if crypto_max_leverage is not None else (
        getattr(settings, "CRYPTO_MAX_LEVERAGE", 5.0) if settings is not None else 5.0
    )

    if entry_price <= 0 or risk_per_share <= 0 or equity <= 0:
        return SizingResult(
            entry_price=entry_price,
            sl=sl,
            tp=0.0,
            requested_qty=0,
            risk_per_share=risk_per_share,
            risk_inr=0.0,
            risk_pct=0.0,
            rejection_reason="size_below_min",
            notional=0.0,
        )

    # 1. Determine risk budget r
    p_val: float | None = None
    kelly_f: float | None = None

    if risk_inr is not None:
        r = float(risk_inr)
    elif trade_history_total is not None:
        r, p_val, kelly_f = calculate_risk_budget(
            equity=equity,
            max_risk_pct=max_risk_pct,
            trade_history_wins=trade_history_wins,
            trade_history_total=trade_history_total,
            rr=rr,
            cost_r=cost_r,
        )
    else:
        # Legacy fallback when trade history is not tracked
        effective_pct = max_risk_pct if max_risk_pct is not None else (
            getattr(settings, "MAX_RISK_PER_TRADE_PCT", 2.0) if settings is not None else 2.0
        )
        r = equity * effective_pct / 100.0

    if r <= 0:
        return SizingResult(
            entry_price=entry_price,
            sl=sl,
            tp=0.0,
            requested_qty=0,
            risk_per_share=risk_per_share,
            risk_inr=0.0,
            risk_pct=0.0,
            rejection_reason="size_below_min",
            notional=0.0,
            effective_p=p_val,
            kelly_f=kelly_f,
        )

    # 2. Max qty by risk: floor(r / (price * stop_pct))
    max_qty_by_risk = math.floor(r / risk_per_share)

    # 3. Notional caps by product profile
    if product == "equity_intraday":
        max_notional = equity * max_leverage
    elif product == "equity_delivery":
        max_notional = equity * 1.0
    elif product == "crypto":
        eff_crypto_lev = min(max_leverage, effective_crypto_leverage)
        max_notional = equity * eff_crypto_lev
    else:
        max_notional = equity * max_leverage

    max_qty_by_leverage = math.floor(max_notional / entry_price)

    # 4. Raw quantity bounded by both limits
    raw_qty = min(max_qty_by_risk, max_qty_by_leverage)

    # 5. Quantise to lot boundary
    effective_lot = lot_size if lot_size >= 1 else 1
    qty = (raw_qty // effective_lot) * effective_lot

    # 6. Minimum lot check & rejection
    min_lot = int(math.ceil(min_crypto_lot)) if product == "crypto" else effective_lot
    rejection_reason: str | None = None
    if qty < 1 or qty < min_lot:
        qty = 0
        rejection_reason = "size_below_min"

    actual_risk = qty * risk_per_share
    actual_risk_pct = (actual_risk / equity * 100.0) if equity > 0 else 0.0
    notional = qty * entry_price

    return SizingResult(
        entry_price=entry_price,
        sl=sl,
        tp=0.0,   # tp set by caller after compute_sl_tp
        requested_qty=qty,
        risk_per_share=risk_per_share,
        risk_inr=actual_risk,
        risk_pct=actual_risk_pct,
        rejection_reason=rejection_reason,
        notional=notional,
        effective_p=p_val,
        kelly_f=kelly_f,
    )


def check_sector_budget(
    sector: str,
    new_proposal_risk_inr: float,
    open_positions_by_sector: dict[str, float],  # {sector: total_open_risk_inr}
    equity: float,
    sector_risk_budget_pct: float,
) -> tuple[bool, float, float]:
    """
    Check if adding a new proposal would breach the same-sector risk budget.

    Args:
        sector:                    sector of the new proposal
        new_proposal_risk_inr:     risk in INR of the new proposal
        open_positions_by_sector:  current open position risk grouped by sector
        equity:                    current account equity
        sector_risk_budget_pct:    max % of equity for one sector (e.g. 3.0)

    Returns:
        (budget_ok, current_sector_risk, max_allowed):
          budget_ok=True if the proposal fits within the budget.
    """
    max_sector_risk = equity * sector_risk_budget_pct / 100
    current_risk = open_positions_by_sector.get(sector, 0.0)
    remaining = max_sector_risk - current_risk
    budget_ok = new_proposal_risk_inr <= remaining
    return budget_ok, current_risk, max_sector_risk
