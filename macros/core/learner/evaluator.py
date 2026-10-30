"""
core/learner/evaluator.py — Strategy promotion gate and readiness evaluator.

Promotion Gate Criteria:
  1. Paper trades >= 100
  2. Expectancy > 0 after all transaction costs (slippage + fees)
  3. Profit factor > 1.3
  If any criterion fails -> flagged as "unproven" with the specific rejection reason.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class PromotionResult:
    strategy_name: str
    promoted: bool
    status: str  # "promoted" or "unproven"
    total_trades: int
    expectancy_after_cost: float
    profit_factor: float
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy_name": self.strategy_name,
            "promoted": self.promoted,
            "status": self.status,
            "total_trades": self.total_trades,
            "expectancy_after_cost": round(self.expectancy_after_cost, 4),
            "profit_factor": round(self.profit_factor, 2),
            "reason": self.reason,
        }


def evaluate_strategy_promotion(
    strategy_name: str,
    total_trades: int,
    expectancy_after_cost: float,
    profit_factor: float,
    min_trades: int = 100,
    min_profit_factor: float = 1.3,
) -> PromotionResult:
    """
    Evaluates whether a strategy satisfies the promotion gate.
    """
    if total_trades < min_trades:
        return PromotionResult(
            strategy_name=strategy_name,
            promoted=False,
            status="unproven",
            total_trades=total_trades,
            expectancy_after_cost=expectancy_after_cost,
            profit_factor=profit_factor,
            reason=f"trades_below_threshold: {total_trades} < {min_trades}",
        )

    if expectancy_after_cost <= 0.0:
        return PromotionResult(
            strategy_name=strategy_name,
            promoted=False,
            status="unproven",
            total_trades=total_trades,
            expectancy_after_cost=expectancy_after_cost,
            profit_factor=profit_factor,
            reason=f"negative_expectancy_after_costs: {expectancy_after_cost:.4f} <= 0.0",
        )

    if profit_factor <= min_profit_factor:
        return PromotionResult(
            strategy_name=strategy_name,
            promoted=False,
            status="unproven",
            total_trades=total_trades,
            expectancy_after_cost=expectancy_after_cost,
            profit_factor=profit_factor,
            reason=f"profit_factor_below_threshold: {profit_factor:.2f} <= {min_profit_factor:.2f}",
        )

    return PromotionResult(
        strategy_name=strategy_name,
        promoted=True,
        status="promoted",
        total_trades=total_trades,
        expectancy_after_cost=expectancy_after_cost,
        profit_factor=profit_factor,
        reason="Promotion gate criteria satisfied (>= 100 trades, E > 0 after costs, PF > 1.3)",
    )


def evaluate_trades_for_promotion(
    strategy_name: str,
    trades: list[Any],
    min_trades: int = 100,
    min_profit_factor: float = 1.3,
) -> PromotionResult:
    """
    Computes metrics from a list of TradeRecord objects or dicts and evaluates promotion gate.
    """
    total_trades = len(trades)
    if total_trades == 0:
        return evaluate_strategy_promotion(
            strategy_name=strategy_name,
            total_trades=0,
            expectancy_after_cost=0.0,
            profit_factor=0.0,
            min_trades=min_trades,
            min_profit_factor=min_profit_factor,
        )

    net_pnls = [
        getattr(t, "net_pnl", t.get("net_pnl", 0.0) if isinstance(t, dict) else 0.0)
        for t in trades
    ]
    gross_gains = sum(p for p in net_pnls if p > 0)
    gross_losses = abs(sum(p for p in net_pnls if p < 0))

    expectancy_after_cost = sum(net_pnls) / total_trades
    if gross_losses > 0:
        profit_factor = gross_gains / gross_losses
    else:
        profit_factor = 99.0 if gross_gains > 0 else 0.0

    return evaluate_strategy_promotion(
        strategy_name=strategy_name,
        total_trades=total_trades,
        expectancy_after_cost=expectancy_after_cost,
        profit_factor=profit_factor,
        min_trades=min_trades,
        min_profit_factor=min_profit_factor,
    )
