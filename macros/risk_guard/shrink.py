"""
risk_guard/shrink.py — Shrink-before-block position sizing logic.

Rule:
- If a proposal requests a quantity exceeding the allowed risk or capital budget,
  shrink the position size to the maximum permissible lots rather than blocking outright.
- If even 1 lot exceeds the allowable budget, cleanly reject.
"""

from __future__ import annotations

import logging

from config import settings

logger = logging.getLogger(__name__)


def shrink_proposal_size(
    requested_qty: int,
    price: float,
    sl: float,
    max_risk_amount: float,
    available_capital: float,
    lot_size: int = 1,
    leverage: float = 1.0,
    slippage_pct: float | None = None,
) -> tuple[str, int, str | None]:
    """
    Evaluate requested quantity and shrink if necessary to conform to hard budgets.

    Returns:
      (verdict, approved_qty, reason)
      - verdict: "APPROVED" | "SHRUNK" | "REJECTED"
    """
    if requested_qty <= 0:
        return "REJECTED", 0, "Requested quantity must be positive"

    stop_distance = abs(price - sl)
    if stop_distance <= 0.0:
        return "REJECTED", 0, "Stop loss price must not equal entry price"

    # Include slippage in risk per unit (P4): default from settings if not explicitly passed
    slip = slippage_pct if slippage_pct is not None else (settings.COINDCX_SLIPPAGE_PCT or 0.0)
    slippage_per_unit = price * (slip / 100.0)
    risk_per_unit = stop_distance + slippage_per_unit

    # Max quantity allowed by risk limit
    max_qty_by_risk = int(max_risk_amount // risk_per_unit)

    # Max quantity allowed by available capital accounting for leverage
    effective_capital = available_capital * max(1.0, float(leverage))
    max_qty_by_capital = int(effective_capital // price)

    # Combined cap
    max_permissible = min(max_qty_by_risk, max_qty_by_capital)

    # Quantize to lot size multiples
    allowed_qty = (max_permissible // lot_size) * lot_size

    if allowed_qty < lot_size:
        return (
            "REJECTED",
            0,
            f"Risk budget (₹{max_risk_amount:.2f}) or leveraged capital "
            f"(₹{effective_capital:.2f}) insufficient for min lot size ({lot_size})",
        )

    if allowed_qty < requested_qty:
        logger.info(
            "Shrink-before-block applied: requested %d -> approved %d "
            "(risk_per_unit=%.2f, max_risk=%.2f)",
            requested_qty,
            allowed_qty,
            risk_per_unit,
            max_risk_amount,
        )
        return (
            "SHRUNK",
            allowed_qty,
            f"Position shrunk from {requested_qty} to {allowed_qty} to satisfy risk limits",
        )

    return "APPROVED", requested_qty, None


# Backward compatibility alias
shrink_position_size = shrink_proposal_size
