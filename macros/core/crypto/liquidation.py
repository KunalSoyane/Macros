"""
core/crypto/liquidation.py — Liquidation price calculator and breach detector.

Security Gate (Phase 9):
  - Leverage must satisfy 1.0 <= L <= MAX_LEVERAGE (5.0).
  - Liquidation is triggered when market price breaches liquidation_price.
  - Maintenance Margin Rate (MMR) = 2% (CoinDCX default).

Liquidation formulas:
  Long:  liq_price = entry_price * (1 - 1/L + MMR)
  Short: liq_price = entry_price * (1 + 1/L - MMR)

Margin used:
  margin_used = (qty * entry_price) / leverage
"""

from __future__ import annotations

from dataclasses import dataclass

from config import settings

MAINTENANCE_MARGIN_RATE: float = 0.02  # 2% maintenance margin for CoinDCX


class LeverageViolation(ValueError):
    """Raised when leverage is outside the allowed range [1.0, MAX_LEVERAGE]."""


@dataclass(frozen=True)
class LiquidationInfo:
    """Output of the liquidation calculator."""

    side: str           # LONG or SHORT
    entry_price: float
    leverage: float
    liquidation_price: float
    margin_used: float  # INR / USDT value of collateral posted
    mmr: float          # Maintenance margin rate used


def calculate_liquidation(
    entry_price: float,
    qty: float,
    leverage: float,
    side: str,
    max_leverage: float | None = None,
) -> LiquidationInfo:
    """
    Calculate liquidation price and margin used for a leveraged crypto position.

    :param entry_price: Entry fill price (USDT per unit).
    :param qty: Position size in base units (e.g. BTC).
    :param leverage: Leverage multiplier used (1.0 to MAX_LEVERAGE).
    :param side: 'LONG' or 'SHORT'.
    :param max_leverage: Override max leverage (defaults to settings.MAX_LEVERAGE).
    :raises LeverageViolation: If leverage is outside [1.0, max_leverage].
    :returns: LiquidationInfo with all computed values.
    """
    max_lev = max_leverage if max_leverage is not None else settings.MAX_LEVERAGE

    if leverage < 1.0 or leverage > max_lev:
        raise LeverageViolation(
            f"Leverage {leverage}x is outside allowed range [1.0, {max_lev}x]. "
            f"Phase 9 Security Gate: MAX_LEVERAGE = {max_lev}."
        )

    side_upper = side.upper()
    mmr = MAINTENANCE_MARGIN_RATE

    if side_upper == "LONG":
        liq_price = entry_price * (1.0 - 1.0 / leverage + mmr)
    elif side_upper == "SHORT":
        liq_price = entry_price * (1.0 + 1.0 / leverage - mmr)
    else:
        raise ValueError(f"Unknown side '{side}'; must be LONG or SHORT.")

    liq_price = round(liq_price, 4)
    notional = entry_price * qty
    margin_used = round(notional / leverage, 4)

    return LiquidationInfo(
        side=side_upper,
        entry_price=entry_price,
        leverage=leverage,
        liquidation_price=liq_price,
        margin_used=margin_used,
        mmr=mmr,
    )


def is_liquidated(
    liq_info: LiquidationInfo,
    current_high: float,
    current_low: float,
) -> bool:
    """
    Return True if the position's liquidation price was breached in the current bar.

    For LONG positions: low <= liquidation_price  → liquidated.
    For SHORT positions: high >= liquidation_price → liquidated.

    :param liq_info: LiquidationInfo returned by calculate_liquidation.
    :param current_high: Bar high price.
    :param current_low: Bar low price.
    """
    if liq_info.side == "LONG":
        return current_low <= liq_info.liquidation_price
    else:  # SHORT
        return current_high >= liq_info.liquidation_price
