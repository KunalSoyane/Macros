"""
core/backtest/registry.py — Strategy plugin discovery and registry for backtesting.
"""

from __future__ import annotations

from typing import Type

from core.strategies.base import BaseStrategy
from core.strategies.breakout import BreakoutStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.momentum import MomentumStrategy


class StrategyRegistry:
    """Registry of built-in and external strategy plugins."""

    def __init__(self) -> None:
        self._registry: dict[str, Type[BaseStrategy]] = {
            "momentum": MomentumStrategy,
            "mean_reversion": MeanReversionStrategy,
            "breakout": BreakoutStrategy,
        }

    def register(self, strategy_cls: Type[BaseStrategy]) -> None:
        name = getattr(strategy_cls, "name", None)
        if not name:
            raise ValueError(f"Strategy {strategy_cls} must declare a 'name' attribute.")
        self._registry[name] = strategy_cls

    def get(self, name: str, **kwargs) -> BaseStrategy:
        if name not in self._registry:
            raise KeyError(f"Strategy '{name}' not found in registry. Available: {list(self._registry.keys())}")
        return self._registry[name](**kwargs)

    def list_strategies(self) -> list[str]:
        return list(self._registry.keys())

    def get_all_builtins(self) -> list[BaseStrategy]:
        return [cls() for cls in self._registry.values()]


# Default singleton instance
strategy_registry = StrategyRegistry()
