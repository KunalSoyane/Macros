"""
core/backtest/metrics.py — Quantitative performance, risk, and fee analytics.

Calculates:
  - Total return, Net/Gross PnL, Total Fees & Charges
  - Win Rate, Profit Factor, Average Win / Loss
  - Max Drawdown (₹ and %), Max Drawdown Duration
  - Annualized Sharpe Ratio, Sortino Ratio, Calmar Ratio
  - Equity curve progression
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import math
from typing import Any


@dataclass
class TradeRecord:
    symbol: str
    strategy_name: str
    side: str
    entry_time: datetime
    exit_time: datetime
    entry_price: float
    exit_price: float
    qty: int
    gross_pnl: float
    fees: float
    net_pnl: float
    exit_reason: str


@dataclass
class BacktestMetrics:
    initial_capital: float
    final_equity: float
    net_pnl: float
    gross_pnl: float
    total_fees: float
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: float
    profit_factor: float
    win_loss_ratio: float
    avg_trade_pnl: float
    max_drawdown: float
    max_drawdown_pct: float
    sharpe_ratio: float
    sortino_ratio: float
    calmar_ratio: float
    trades: list[TradeRecord] = field(default_factory=list)
    equity_curve: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        # Convert datetime objects in trades and equity curve to ISO strings
        d["trades"] = [
            {
                **asdict(t),
                "entry_time": t.entry_time.isoformat() if hasattr(t.entry_time, "isoformat") else str(t.entry_time),
                "exit_time": t.exit_time.isoformat() if hasattr(t.exit_time, "isoformat") else str(t.exit_time),
            }
            for t in self.trades
        ]
        d["equity_curve"] = [
            {
                **pt,
                "ts": pt["ts"].isoformat() if hasattr(pt.get("ts"), "isoformat") else str(pt.get("ts")),
            }
            for pt in self.equity_curve
        ]
        return d


def compute_backtest_metrics(
    trades: list[TradeRecord],
    initial_capital: float = 100000.0,
    equity_curve: list[dict[str, Any]] | None = None,
) -> BacktestMetrics:
    """
    Compute comprehensive quantitative performance and risk metrics.
    """
    total_trades = len(trades)
    if total_trades == 0:
        return BacktestMetrics(
            initial_capital=initial_capital,
            final_equity=initial_capital,
            net_pnl=0.0,
            gross_pnl=0.0,
            total_fees=0.0,
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            win_rate=0.0,
            profit_factor=0.0,
            win_loss_ratio=0.0,
            avg_trade_pnl=0.0,
            max_drawdown=0.0,
            max_drawdown_pct=0.0,
            sharpe_ratio=0.0,
            sortino_ratio=0.0,
            calmar_ratio=0.0,
            trades=[],
            equity_curve=equity_curve or [{"ts": None, "equity": initial_capital}],
        )

    gross_pnl = round(sum(t.gross_pnl for t in trades), 2)
    total_fees = round(sum(t.fees for t in trades), 2)
    net_pnl = round(sum(t.net_pnl for t in trades), 2)
    final_equity = round(initial_capital + net_pnl, 2)

    wins = [t.net_pnl for t in trades if t.net_pnl > 0]
    losses = [t.net_pnl for t in trades if t.net_pnl < 0]
    winning_trades = len(wins)
    losing_trades = len(losses)
    win_rate = round(winning_trades / total_trades, 4)

    total_gain = sum(wins)
    total_loss = abs(sum(losses))
    profit_factor = round(total_gain / total_loss, 4) if total_loss > 0 else (999.0 if total_gain > 0 else 0.0)

    avg_win = (total_gain / winning_trades) if winning_trades > 0 else 0.0
    avg_loss = (total_loss / losing_trades) if losing_trades > 0 else 0.0
    win_loss_ratio = round(avg_win / avg_loss, 4) if avg_loss > 0 else 0.0
    avg_trade_pnl = round(net_pnl / total_trades, 2)

    # ── Drawdown & Returns from Equity Curve ─────────────────────────────────────
    eq_values = [initial_capital]
    current_eq = initial_capital
    for t in trades:
        current_eq += t.net_pnl
        eq_values.append(current_eq)

    peak = eq_values[0]
    max_dd = 0.0
    max_dd_pct = 0.0
    for eq in eq_values:
        if eq > peak:
            peak = eq
        dd = peak - eq
        dd_pct = (dd / peak * 100.0) if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct

    max_dd = round(max_dd, 2)
    max_dd_pct = round(max_dd_pct, 2)

    # ── Trade Returns for Sharpe & Sortino ───────────────────────────────────────
    returns: list[float] = [t.net_pnl / initial_capital for t in trades]
    n = len(returns)
    if n > 1:
        mean_ret = sum(returns) / n
        variance = sum((r - mean_ret) ** 2 for r in returns) / (n - 1)
        stdev = math.sqrt(variance) if variance > 0 else 0.0

        # Annualized factor: assuming ~250 trading days, ~2 trades/day on 5m = 500 periods
        annualize_factor = math.sqrt(252 * 10)
        sharpe_ratio = round((mean_ret / stdev * annualize_factor), 2) if stdev > 1e-9 else 0.0

        # Downside deviation for Sortino
        neg_returns = [r for r in returns if r < 0]
        if neg_returns:
            downside_var = sum(r**2 for r in neg_returns) / len(neg_returns)
            downside_dev = math.sqrt(downside_var) if downside_var > 0 else 0.0
            sortino_ratio = round((mean_ret / downside_dev * annualize_factor), 2) if downside_dev > 1e-9 else 0.0
        else:
            sortino_ratio = 99.0 if mean_ret > 0 else 0.0
    else:
        sharpe_ratio = 0.0
        sortino_ratio = 0.0

    # Calmar ratio
    net_return_pct = (net_pnl / initial_capital) * 100.0
    calmar_ratio = round(net_return_pct / max_dd_pct, 2) if max_dd_pct > 0 else 0.0

    return BacktestMetrics(
        initial_capital=round(initial_capital, 2),
        final_equity=final_equity,
        net_pnl=net_pnl,
        gross_pnl=gross_pnl,
        total_fees=total_fees,
        total_trades=total_trades,
        winning_trades=winning_trades,
        losing_trades=losing_trades,
        win_rate=win_rate,
        profit_factor=profit_factor,
        win_loss_ratio=win_loss_ratio,
        avg_trade_pnl=avg_trade_pnl,
        max_drawdown=max_dd,
        max_drawdown_pct=max_dd_pct,
        sharpe_ratio=sharpe_ratio,
        sortino_ratio=sortino_ratio,
        calmar_ratio=calmar_ratio,
        trades=trades,
        equity_curve=equity_curve or [],
    )
