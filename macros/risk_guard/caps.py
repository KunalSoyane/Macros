"""
risk_guard/caps.py — Hard caps enforcement for Macros.

Validates:
- Maximum risk per trade (<= 2% equity)
- Maximum simultaneous open positions (<= 3)
- Sector risk budget (<= 3% equity)
- Leverage bounds (<= 5x for crypto, <= 1x for equity CNC)
"""

from __future__ import annotations

import logging

from config import settings

logger = logging.getLogger(__name__)


class CapBreachError(ValueError):
    """Raised when an order or proposal exceeds non-shrinkable risk limits."""
    pass


class RiskCapsValidator:
    """Evaluates proposals against immutable hard caps."""

    def __init__(
        self,
        max_risk_pct: float | None = None,
        max_open_positions: int | None = None,
        max_sector_risk_pct: float | None = None,
        max_leverage: float | None = None,
        max_daily_trades: int | None = None,
    ) -> None:
        self.max_risk_pct = max_risk_pct or settings.MAX_RISK_PER_TRADE_PCT
        self.max_open_positions = max_open_positions or settings.MAX_OPEN_POSITIONS
        self.max_sector_risk_pct = max_sector_risk_pct or settings.SECTOR_RISK_BUDGET_PCT
        self.max_leverage = max_leverage or settings.MAX_LEVERAGE
        self.max_daily_trades = (
            max_daily_trades
            if max_daily_trades is not None
            else getattr(settings, "MAX_TRADES_PER_DAY", 6)
        )

    def check_open_positions_limit(self, current_open_count: int) -> None:
        """Reject new entry if max open positions reached."""
        if current_open_count >= self.max_open_positions:
            raise CapBreachError(
                f"Max open positions limit ({self.max_open_positions}) reached. "
                f"Current: {current_open_count}"
            )

    def check_daily_trades_limit(self, current_daily_trades: int) -> None:
        """Reject new entry if max daily trades reached."""
        if current_daily_trades >= self.max_daily_trades:
            raise CapBreachError(
                f"Max daily trades limit ({self.max_daily_trades}) reached. "
                f"Current: {current_daily_trades}"
            )

    def check_sector_risk_budget(
        self,
        sector_risk_amount: float,
        new_risk_amount: float,
        equity: float,
    ) -> None:
        """Reject entry if proposed trade exceeds sector risk budget."""
        if equity <= 0:
            raise CapBreachError("Equity non-positive; trading disallowed.")
        max_sector_risk = equity * (self.max_sector_risk_pct / 100.0)
        total_sector_risk = sector_risk_amount + new_risk_amount
        if total_sector_risk > max_sector_risk:
            raise CapBreachError(
                f"Sector risk budget ({self.max_sector_risk_pct:.1f}% = ₹{max_sector_risk:.2f}) exceeded: "
                f"current ₹{sector_risk_amount:.2f} + new ₹{new_risk_amount:.2f} = ₹{total_sector_risk:.2f}"
            )

    def check_leverage_limit(
        self,
        total_exposure: float,
        equity: float,
        segment: str = "EQUITY",
        product: str = "MIS",
    ) -> None:
        """Reject entry if leverage limit breached."""
        if equity <= 0:
            raise CapBreachError("Equity non-positive; trading disallowed.")
        leverage = total_exposure / equity
        allowed_leverage = (
            self.max_leverage if (segment.upper() == "CRYPTO" or product.upper() == "MIS") else 1.0
        )
        if leverage > allowed_leverage:
            raise CapBreachError(
                f"Leverage limit ({allowed_leverage:.1f}x) exceeded: requested {leverage:.2f}x"
            )

    def calculate_trade_risk(self, qty: int, price: float, sl: float) -> float:
        """Calculate absolute monetary risk for a proposed position."""
        risk_per_share = abs(price - sl)
        return float(qty * risk_per_share)

    def get_max_allowed_risk_amount(self, equity: float) -> float:
        """Return maximum INR risk amount for a single trade."""
        return float(equity * (self.max_risk_pct / 100.0))

    def check_account_exposure(
        self,
        existing_notional: float,
        existing_margin: float,
        new_notional: float,
        new_margin: float,
        equity: float,
    ) -> None:
        """
        Account-wide exposure gate (P2).

        Two complementary constraints — BOTH must be satisfied:

        1. Margin constraint:
              sum(notional_i / leverage_i) <= equity
           i.e. total_margin = existing_margin + new_margin <= equity
           (Protects against simultaneous multi-leg losses that exceed
            total capital when all positions move against us.)

        2. Gross leverage constraint:
              sum(notional_i) <= MAX_LEVERAGE * equity
           (Caps headline notional so a single-leg catastrophe cannot
            cause losses larger than MAX_LEVERAGE × equity.)

        Raises CapBreachError when either constraint is violated.
        """
        if equity <= 0:
            raise CapBreachError("Equity non-positive; trading disallowed.")

        total_margin = existing_margin + new_margin
        if total_margin > equity:
            free_cash = equity - existing_margin
            raise CapBreachError(
                f"Account margin constraint breached: "
                f"total_margin {total_margin:.2f} > equity {equity:.2f}. "
                f"Free cash {free_cash:.2f} < required margin {new_margin:.2f}."
            )

        total_notional = existing_notional + new_notional
        max_gross_notional = self.max_leverage * equity
        if total_notional > max_gross_notional:
            raise CapBreachError(
                f"Account gross leverage constraint breached: "
                f"total_notional {total_notional:.2f} > {self.max_leverage:.1f}× equity "
                f"({max_gross_notional:.2f}). "
                f"Existing {existing_notional:.2f} + new {new_notional:.2f}."
            )
