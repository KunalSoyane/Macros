"""
core/backtest/walk_forward.py — Walk-Forward analysis and out-of-sample validation.

Splits chronological market data into rolling train (in-sample) and test (out-of-sample)
windows to detect overfitting and evaluate Walk-Forward Efficiency (WFE).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import logging
from typing import Any

from core.backtest.engine import BacktestEngine
from core.backtest.metrics import BacktestMetrics
from core.strategies.base import BaseStrategy

logger = logging.getLogger(__name__)


@dataclass
class WalkForwardWindowResult:
    window_index: int
    train_bars: int
    test_bars: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    is_metrics: dict[str, Any]
    oos_metrics: dict[str, Any]
    wfe: float  # Walk-Forward Efficiency


@dataclass
class WalkForwardSummary:
    strategy_name: str
    symbol: str
    num_windows: int
    avg_wfe: float
    total_oos_net_pnl: float
    is_robust: bool
    status: str  # ROBUST, MODERATE, OVERFIT
    windows: list[WalkForwardWindowResult]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class WalkForwardAnalyzer:
    """
    Executes walk-forward cross-validation over time-series data.
    """

    def __init__(
        self,
        strategy: BaseStrategy,
        n_splits: int = 3,
        train_ratio: float = 0.70,
        initial_capital: float = 100000.0,
        slippage_pct: float = 0.0005,
    ) -> None:
        self.strategy = strategy
        self.n_splits = max(2, n_splits)
        self.train_ratio = max(0.5, min(0.85, train_ratio))
        self.initial_capital = initial_capital
        self.slippage_pct = slippage_pct

    def analyze(
        self,
        symbol: str,
        candles: list[dict[str, Any]],
    ) -> WalkForwardSummary:
        """
        Partition candles into rolling train/test windows and evaluate performance.
        """
        total_bars = len(candles)
        # Ensure we have enough bars (at least 55 bars per partition)
        min_required = 55 * 2
        if total_bars < min_required:
            logger.warning("Insufficient bars for walk forward: %d < %d", total_bars, min_required)
            return WalkForwardSummary(
                strategy_name=self.strategy.name,
                symbol=symbol,
                num_windows=0,
                avg_wfe=0.0,
                total_oos_net_pnl=0.0,
                is_robust=False,
                status="INSUFFICIENT_DATA",
                windows=[],
            )

        window_size = total_bars // self.n_splits
        # Overlapping or rolling windows: step size = (total_bars - window_size) / (n_splits - 1)
        step = max(1, (total_bars - window_size) // max(1, self.n_splits - 1)) if self.n_splits > 1 else window_size

        window_results: list[WalkForwardWindowResult] = []
        total_oos_pnl = 0.0
        wfe_list: list[float] = []

        for w_idx in range(self.n_splits):
            start_idx = w_idx * step
            end_idx = min(total_bars, start_idx + window_size)
            if end_idx - start_idx < 80:
                continue

            sub_candles = candles[start_idx:end_idx]
            train_len = int(len(sub_candles) * self.train_ratio)
            train_slice = sub_candles[:train_len]
            test_slice = sub_candles[train_len:]

            if len(train_slice) < 55 or len(test_slice) < 20:
                continue

            # Run In-Sample backtest
            engine_is = BacktestEngine(
                strategy=self.strategy,
                initial_capital=self.initial_capital,
                slippage_pct=self.slippage_pct,
            )
            is_metrics: BacktestMetrics = engine_is.run(symbol, train_slice)

            # Run Out-Of-Sample backtest
            engine_oos = BacktestEngine(
                strategy=self.strategy,
                initial_capital=self.initial_capital,
                slippage_pct=self.slippage_pct,
            )
            oos_metrics: BacktestMetrics = engine_oos.run(symbol, test_slice)

            total_oos_pnl += oos_metrics.net_pnl

            # Calculate Walk-Forward Efficiency: normalized return comparison
            # WFE = (OOS_Return / OOS_bars) / (IS_Return / IS_bars)
            is_ret_bar = (is_metrics.net_pnl / len(train_slice))
            oos_ret_bar = (oos_metrics.net_pnl / len(test_slice))

            if is_ret_bar > 0:
                wfe = round(oos_ret_bar / is_ret_bar, 4)
            elif is_ret_bar == 0:
                wfe = 1.0 if oos_ret_bar >= 0 else 0.0
            else:
                # If IS had negative return and OOS also negative:
                wfe = round(is_ret_bar / oos_ret_bar, 4) if oos_ret_bar < 0 else 1.0

            wfe_clamped = max(-2.0, min(3.0, wfe))
            wfe_list.append(wfe_clamped)

            t_start = str(train_slice[0].get("timestamp") or train_slice[0].get("ts") or "T0")
            t_end = str(train_slice[-1].get("timestamp") or train_slice[-1].get("ts") or "T1")
            o_start = str(test_slice[0].get("timestamp") or test_slice[0].get("ts") or "T2")
            o_end = str(test_slice[-1].get("timestamp") or test_slice[-1].get("ts") or "T3")

            window_results.append(
                WalkForwardWindowResult(
                    window_index=w_idx + 1,
                    train_bars=len(train_slice),
                    test_bars=len(test_slice),
                    train_start=t_start,
                    train_end=t_end,
                    test_start=o_start,
                    test_end=o_end,
                    is_metrics=is_metrics.to_dict(),
                    oos_metrics=oos_metrics.to_dict(),
                    wfe=wfe_clamped,
                )
            )

        avg_wfe = round(sum(wfe_list) / len(wfe_list), 4) if wfe_list else 0.0
        if avg_wfe >= 0.50 and total_oos_pnl >= 0:
            status = "ROBUST"
            is_robust = True
        elif avg_wfe >= 0.30:
            status = "MODERATE"
            is_robust = True
        else:
            status = "OVERFIT"
            is_robust = False

        return WalkForwardSummary(
            strategy_name=self.strategy.name,
            symbol=symbol,
            num_windows=len(window_results),
            avg_wfe=avg_wfe,
            total_oos_net_pnl=round(total_oos_pnl, 2),
            is_robust=is_robust,
            status=status,
            windows=window_results,
        )
