"""
risk_guard/portfolio.py — Combined portfolio equity calculator.

Phase 9: Computes total equity across:
  - INR cash + INR equity from open equity positions
  - USDT crypto balance converted to INR at a configurable rate

Formula:
  total_equity_inr = inr_equity + (usdt_equity * USDT_INR_RATE)

Default USDT_INR_RATE = 88.50 (approximate, owner-stated).
"""

from __future__ import annotations

from dataclasses import dataclass

# Approximate USDT→INR conversion rate (owner-stated for paper mode)
USDT_INR_RATE: float = 88.50


@dataclass
class PortfolioEquity:
    """Aggregated multi-currency portfolio equity in INR."""

    inr_cash: float
    inr_position_value: float
    inr_unrealized_pnl: float
    inr_equity: float          # inr_cash + inr_position_value + inr_unrealized_pnl

    usdt_cash: float
    usdt_position_value: float
    usdt_unrealized_pnl: float
    usdt_equity: float         # usdt_cash + usdt_position_value + usdt_unrealized_pnl

    usdt_inr_rate: float       # Conversion rate used
    total_equity_inr: float    # Combined in INR


def compute_portfolio_equity(
    *,
    inr_cash: float = 0.0,
    inr_position_value: float = 0.0,
    inr_unrealized_pnl: float = 0.0,
    usdt_cash: float = 0.0,
    usdt_position_value: float = 0.0,
    usdt_unrealized_pnl: float = 0.0,
    usdt_inr_rate: float = USDT_INR_RATE,
) -> PortfolioEquity:
    """
    Compute combined INR portfolio equity.

    :param inr_cash: Available INR cash balance.
    :param inr_position_value: Notional value of open INR (equity) positions.
    :param inr_unrealized_pnl: Unrealised PnL from INR equity positions.
    :param usdt_cash: Available USDT balance (paper crypto wallet).
    :param usdt_position_value: Notional value of open crypto positions in USDT.
    :param usdt_unrealized_pnl: Unrealised PnL from crypto positions in USDT.
    :param usdt_inr_rate: Current USDT→INR conversion rate.
    :returns: PortfolioEquity with all sub-components and combined total.
    """
    inr_equity = inr_cash + inr_position_value + inr_unrealized_pnl
    usdt_equity = usdt_cash + usdt_position_value + usdt_unrealized_pnl
    total_equity_inr = inr_equity + usdt_equity * usdt_inr_rate

    return PortfolioEquity(
        inr_cash=round(inr_cash, 2),
        inr_position_value=round(inr_position_value, 2),
        inr_unrealized_pnl=round(inr_unrealized_pnl, 4),
        inr_equity=round(inr_equity, 2),
        usdt_cash=round(usdt_cash, 4),
        usdt_position_value=round(usdt_position_value, 4),
        usdt_unrealized_pnl=round(usdt_unrealized_pnl, 4),
        usdt_equity=round(usdt_equity, 4),
        usdt_inr_rate=usdt_inr_rate,
        total_equity_inr=round(total_equity_inr, 2),
    )
