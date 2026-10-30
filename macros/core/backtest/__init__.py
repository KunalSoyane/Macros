"""
core/backtest — Fee-aware, walk-forward backtesting engine for Macros.
"""

from core.backtest.engine import BacktestEngine
from core.backtest.metrics import BacktestMetrics, TradeRecord, compute_backtest_metrics
from core.backtest.registry import StrategyRegistry, strategy_registry
from core.backtest.runner import BacktestRunner, generate_backtest_candles
from core.backtest.walk_forward import WalkForwardAnalyzer, WalkForwardSummary

__all__ = [
    "BacktestEngine",
    "BacktestMetrics",
    "BacktestRunner",
    "StrategyRegistry",
    "TradeRecord",
    "WalkForwardAnalyzer",
    "WalkForwardSummary",
    "compute_backtest_metrics",
    "generate_backtest_candles",
    "strategy_registry",
]
