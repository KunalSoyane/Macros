"""
macros/pine/interpreter.py — Declarative Pine Rule IR Evaluator.

Vectorized in-memory evaluation of PineRuleIR indicators and conditions
against OHLCV market candles. Pure data transforms with zero I/O or eval.
"""

from __future__ import annotations

from typing import Any
import numpy as np
import pandas as pd

from pine.schema import PineCondition, PineIndicator, PineOrderRule, PineRuleIR


class PineInterpreter:
    """
    Executes declarative PineRuleIR against a historical candle DataFrame.
    Calculates technical series and evaluates boolean trade rules.
    """

    def __init__(self, ir: PineRuleIR, param_overrides: dict[str, Any] | None = None) -> None:
        self.ir = ir
        self.params: dict[str, Any] = {}
        # Resolve parameters (defaults merged with any overrides)
        for name, p in ir.parameters.items():
            self.params[name] = p.default_value
        if param_overrides:
            self.params.update(param_overrides)

    def evaluate(self, df: pd.DataFrame) -> dict[str, pd.Series]:
        """
        Evaluate all indicators and entry/exit conditions on the given DataFrame.
        Expected columns: open, high, low, close, volume.

        Returns:
            Dictionary containing:
              - Computed indicator series (e.g. 'fast_ma', 'slow_ma')
              - Computed entry boolean masks (e.g. 'entry_long', 'entry_short')
              - Computed exit boolean masks (e.g. 'exit_long')
        """
        if df.empty:
            return {}

        results: dict[str, pd.Series] = {}

        # 1. Base price series
        for col in ("open", "high", "low", "close", "volume"):
            if col in df.columns:
                results[col] = df[col].astype(float)
            else:
                results[col] = pd.Series(0.0, index=df.index)

        # 2. Compute declared indicators
        for ind in self.ir.indicators:
            self._compute_indicator(ind, results, df)

        # 3. Evaluate entry rules
        for entry in self.ir.entries:
            mask = self._eval_condition(entry.condition, results, df.index)
            results[f"entry_{entry.id}"] = mask

        # 4. Evaluate exit rules
        for exit_rule in self.ir.exits:
            mask = self._eval_condition(exit_rule.condition, results, df.index)
            results[f"exit_{exit_rule.id}"] = mask

        return results

    def _resolve_length(self, length_val: int | str) -> int:
        """Resolve indicator length from literal int or parameter reference."""
        if isinstance(length_val, int):
            return length_val
        if length_val in self.params:
            return int(self.params[length_val])
        try:
            return int(length_val)
        except ValueError:
            return 14

    def _compute_indicator(
        self, ind: PineIndicator, series_map: dict[str, pd.Series], df: pd.DataFrame
    ) -> None:
        """Compute indicator series and populate series_map."""
        src_series = series_map.get(ind.source, df["close"].astype(float))
        length = self._resolve_length(ind.length)

        if ind.fn == "sma":
            series_map[ind.id] = src_series.rolling(window=length, min_periods=1).mean()

        elif ind.fn == "ema":
            series_map[ind.id] = src_series.ewm(span=length, adjust=False).mean()

        elif ind.fn == "rsi":
            delta = src_series.diff()
            gain = delta.clip(lower=0.0)
            loss = -delta.clip(upper=0.0)
            avg_gain = gain.ewm(alpha=1.0 / length, adjust=False).mean()
            avg_loss = loss.ewm(alpha=1.0 / length, adjust=False).mean()
            rs = avg_gain / (avg_loss + 1e-9)
            rsi = 100.0 - (100.0 / (1.0 + rs))
            series_map[ind.id] = rsi

        elif ind.fn == "atr":
            h = df["high"].astype(float)
            l = df["low"].astype(float)
            c = df["close"].astype(float)
            tr1 = h - l
            tr2 = (h - c.shift(1)).abs()
            tr3 = (l - c.shift(1)).abs()
            tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)
            series_map[ind.id] = tr.ewm(alpha=1.0 / length, adjust=False).mean()

        elif ind.fn == "bb":
            mult = float(ind.params.get("mult", 2.0))
            basis = src_series.rolling(window=length, min_periods=1).mean()
            std = src_series.rolling(window=length, min_periods=1).std(ddof=0).fillna(0.0)
            series_map[f"{ind.id}_basis"] = basis
            series_map[f"{ind.id}_upper"] = basis + mult * std
            series_map[f"{ind.id}_lower"] = basis - mult * std
            # Default ID resolves to basis
            series_map[ind.id] = basis

        elif ind.fn == "macd":
            fast_len = self._resolve_length(ind.params.get("fast", 12))
            slow_len = self._resolve_length(ind.params.get("slow", 26))
            sig_len = self._resolve_length(ind.params.get("signal", 9))

            ema_fast = src_series.ewm(span=fast_len, adjust=False).mean()
            ema_slow = src_series.ewm(span=slow_len, adjust=False).mean()
            macd_line = ema_fast - ema_slow
            sig_line = macd_line.ewm(span=sig_len, adjust=False).mean()

            series_map[f"{ind.id}_macd"] = macd_line
            series_map[f"{ind.id}_signal"] = sig_line
            series_map[f"{ind.id}_hist"] = macd_line - sig_line
            series_map[ind.id] = macd_line

    def _get_operand_series(
        self, operand: Any, series_map: dict[str, pd.Series], index: pd.Index
    ) -> pd.Series | float:
        """Resolve operand to a pandas Series or constant scalar."""
        if isinstance(operand, str):
            # Check if it matches an indicator or price series
            if operand in series_map:
                return series_map[operand]
            if operand in self.params:
                return float(self.params[operand])
            # Check for BB sub-components like 'bb_upper' or 'bb.upper'
            clean_op = operand.replace(".", "_")
            if clean_op in series_map:
                return series_map[clean_op]
            try:
                return float(operand)
            except ValueError:
                return pd.Series(0.0, index=index)
        elif isinstance(operand, (int, float)):
            return float(operand)
        elif isinstance(operand, bool):
            return pd.Series(operand, index=index)
        return pd.Series(0.0, index=index)

    def _eval_condition(
        self, cond: PineCondition, series_map: dict[str, pd.Series], index: pd.Index
    ) -> pd.Series:
        """Evaluate a PineCondition tree into a boolean pandas Series."""
        op = cond.op

        if op == "crossover":
            a = self._get_operand_series(cond.left, series_map, index)
            b = self._get_operand_series(cond.right, series_map, index)
            a_prev = a.shift(1) if isinstance(a, pd.Series) else a
            b_prev = b.shift(1) if isinstance(b, pd.Series) else b
            mask = (a_prev <= b_prev) & (a > b)
            return mask.fillna(False)

        elif op == "crossunder":
            a = self._get_operand_series(cond.left, series_map, index)
            b = self._get_operand_series(cond.right, series_map, index)
            a_prev = a.shift(1) if isinstance(a, pd.Series) else a
            b_prev = b.shift(1) if isinstance(b, pd.Series) else b
            mask = (a_prev >= b_prev) & (a < b)
            return mask.fillna(False)

        elif op in (">", "<", ">=", "<=", "==", "!="):
            a = self._get_operand_series(cond.left, series_map, index)
            b = self._get_operand_series(cond.right, series_map, index)
            if op == ">":
                return (a > b).fillna(False) if isinstance(a, pd.Series) else pd.Series(a > b, index=index)
            elif op == "<":
                return (a < b).fillna(False) if isinstance(a, pd.Series) else pd.Series(a < b, index=index)
            elif op == ">=":
                return (a >= b).fillna(False) if isinstance(a, pd.Series) else pd.Series(a >= b, index=index)
            elif op == "<=":
                return (a <= b).fillna(False) if isinstance(a, pd.Series) else pd.Series(a <= b, index=index)
            elif op == "==":
                return (a == b).fillna(False) if isinstance(a, pd.Series) else pd.Series(a == b, index=index)
            elif op == "!=":
                return (a != b).fillna(False) if isinstance(a, pd.Series) else pd.Series(a != b, index=index)

        elif op == "and":
            res = pd.Series(True, index=index)
            for sub in cond.sub_conditions:
                res = res & self._eval_condition(sub, series_map, index)
            return res

        elif op == "or":
            res = pd.Series(False, index=index)
            for sub in cond.sub_conditions:
                res = res | self._eval_condition(sub, series_map, index)
            return res

        elif op == "not":
            if cond.sub_conditions:
                return ~self._eval_condition(cond.sub_conditions[0], series_map, index)
            return pd.Series(False, index=index)

        return pd.Series(False, index=index)
