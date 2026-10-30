"""
macros/pine/parser.py — Sandboxed Pine Script v5 Parser & IR Compiler.

Converts a documented Pine Script v5 subset into a Declarative Rule IR (PineRuleIR).

SECURITY GATES:
- Reject payloads > 64 KB or > 1,000 lines (PineSizeLimitExceeded).
- Reject recursive expression depth > 20 (PineRecursionLimitExceeded).
- Reject hostile Python primitives (__import__, exec, eval, open, os, sys, etc.) (PineSecurityViolation).
- Strictly declarative output: returns PineRuleIR data structure, never executable code.
- Descriptive error messages for unsupported Pine Script constructs.
"""

from __future__ import annotations

import re
from typing import Any

from pine.errors import (
    PineRecursionLimitExceeded,
    PineSecurityViolation,
    PineSizeLimitExceeded,
    PineSyntaxError,
    PineUnsupportedFeatureError,
)
from pine.schema import (
    PineCondition,
    PineIndicator,
    PineOrderRule,
    PineParameter,
    PineRuleIR,
)

MAX_PAYLOAD_BYTES = 64 * 1024  # 64 KB
MAX_LINES = 1000
MAX_EXPR_DEPTH = 20

# Forbidden tokens that indicate code injection or non-Pine execution attempts
FORBIDDEN_PATTERNS = [
    r"\b__\w+__\b",
    r"\bimport\b",
    r"\bexec\b",
    r"\beval\b",
    r"\bcompile\b",
    r"\bopen\b",
    r"\bos\.",
    r"\bsys\.",
    r"\bsubprocess\b",
    r"\bsocket\b",
    r"\bbuiltins\b",
    r"\bglobals\b",
    r"\blocals\b",
    r"\bgetattr\b",
    r"\bsetattr\b",
]

# Explicitly unsupported Pine v5 subsystems
UNSUPPORTED_FEATURES = {
    "request.security": "Multi-timeframe requests (request.security) are not supported in v1.",
    "security(": "Legacy security() calls are not supported in v1.",
    "array.": "Custom mutable array manipulation (array.*) is not supported in v1.",
    "matrix.": "Matrix algebra (matrix.*) is not supported in v1.",
    "strategy.risk.": "strategy.risk rules are prohibited; risk limits are strictly governed by Macros Risk Guard.",
    "table.": "Table UI rendering is not supported in headless execution.",
}


class PineParser:
    """
    Sandboxed recursive parser for Pine Script v5 strategies.
    Produces a declarative PineRuleIR schema instance.
    """

    def __init__(self, script: str) -> None:
        self.raw_script = script
        self._validate_security_and_size()

        self.strategy_name = "PineStrategy"
        self.overlay = True
        self.default_qty_type = "percent_of_equity"
        self.default_qty_value = 10.0

        self.parameters: dict[str, PineParameter] = {}
        self.indicators: list[PineIndicator] = {}  # id -> PineIndicator
        self.indicator_vars: set[str] = set()
        self.conditions: dict[str, PineCondition] = {}
        self.entries: list[PineOrderRule] = []
        self.exits: list[PineOrderRule] = []

    def _validate_security_and_size(self) -> None:
        """Gate 1: Enforce payload size, line bounds, and code execution checks."""
        encoded = self.raw_script.encode("utf-8")
        if len(encoded) > MAX_PAYLOAD_BYTES:
            raise PineSizeLimitExceeded(
                f"Script payload ({len(encoded)} bytes) exceeds the 64 KB limit."
            )

        lines = self.raw_script.splitlines()
        if len(lines) > MAX_LINES:
            raise PineSizeLimitExceeded(
                f"Script line count ({len(lines)}) exceeds maximum permitted 1000 lines."
            )

        # Check for forbidden code-injection attempts
        for pat in FORBIDDEN_PATTERNS:
            match = re.search(pat, self.raw_script, re.IGNORECASE)
            if match:
                raise PineSecurityViolation(
                    f"Security Gate Violation: Forbidden token '{match.group(0)}' detected in Pine script."
                )

        # Check for unsupported Pine features with helpful hints
        for feature, hint in UNSUPPORTED_FEATURES.items():
            if feature in self.raw_script:
                raise PineUnsupportedFeatureError(feature=feature, hint=hint)

    def parse(self) -> PineRuleIR:
        """Parse raw script into structured PineRuleIR."""
        lines = self.raw_script.splitlines()
        i = 0
        current_if_cond: PineCondition | None = None

        while i < len(lines):
            line_no = i + 1
            raw_line = lines[i]
            line = raw_line.split("//")[0].strip()  # Strip comments and trailing spaces

            if not line:
                i += 1
                continue

            # Detect indentation reduction (exit of if block)
            if current_if_cond is not None and not (raw_line.startswith(" ") or raw_line.startswith("\t")):
                current_if_cond = None

            # 1. Strategy header: strategy("Title", ...)
            if line.startswith("strategy(") or line.startswith("strategy "):
                self._parse_strategy_header(line, line_no)
                i += 1
                continue

            # 2. Version annotation: //@version=5
            if line.startswith("@version") or line.startswith("//@version"):
                i += 1
                continue

            # 3. If condition header: if condition or if (condition)
            if line.startswith("if "):
                cond_expr = line[3:].rstrip(":").strip()
                current_if_cond = self._parse_condition_expr(cond_expr, line_no, depth=0)
                i += 1
                continue

            # 4. Strategy orders: strategy.entry / strategy.close / strategy.exit
            if "strategy.entry(" in line:
                self._parse_strategy_entry(line, line_no, active_if_cond=current_if_cond)
                i += 1
                continue

            if "strategy.close(" in line:
                self._parse_strategy_close(line, line_no, active_if_cond=current_if_cond)
                i += 1
                continue

            if "strategy.exit(" in line:
                self._parse_strategy_exit(line, line_no, active_if_cond=current_if_cond)
                i += 1
                continue

            # 5. Assignments: var = expr
            if "=" in line and not any(line.startswith(kw) for kw in ("plot", "hline", "bgcolor")):
                self._parse_assignment(line, line_no)
                i += 1
                continue

            # 6. Harmless plotting directives (ignore gracefully)
            if any(line.startswith(kw) for kw in ("plot", "hline", "bgcolor", "fill", "barcolor")):
                i += 1
                continue

            # Any other unknown construct
            i += 1

        return PineRuleIR(
            name=self.strategy_name,
            overlay=self.overlay,
            default_qty_type=self.default_qty_type,
            default_qty_value=self.default_qty_value,
            parameters=self.parameters,
            indicators=list(self.indicators.values()),
            entries=self.entries,
            exits=self.exits,
        )

    def _parse_strategy_header(self, line: str, line_no: int) -> None:
        """Parse strategy('Title', overlay=true, ...) call."""
        m_title = re.search(r'strategy\(\s*["\']([^"\']+)["\']', line)
        if m_title:
            self.strategy_name = m_title.group(1).strip()

        if "overlay=true" in line or "overlay = true" in line:
            self.overlay = True
        elif "overlay=false" in line or "overlay = false" in line:
            self.overlay = False

    def _parse_assignment(self, line: str, line_no: int) -> None:
        """Parse variable assignment: x = input.int(...) or y = ta.sma(...)."""
        parts = line.split("=", 1)
        var_name = parts[0].strip().split()[-1]  # Handles 'var float x = ...' or 'x = ...'
        expr = parts[1].strip()

        # Check for input.*
        if expr.startswith("input.") or expr.startswith("input("):
            self._parse_input(var_name, expr, line_no)
            return

        # Check for crossover / crossunder conditions or comparisons first
        if "ta.crossover" in expr or "ta.crossunder" in expr or any(op in expr for op in (">", "<", "==", "!=", " and ", " or ", "not ")):
            cond = self._parse_condition_expr(expr, line_no, depth=0)
            self.conditions[var_name] = cond
            return

        # Check for ta.* technical indicators
        if "ta." in expr:
            self._parse_indicator_assignment(var_name, expr, line_no)
            return

        # Check for condition expressions (crossover, comparisons, booleans)
        cond = self._try_parse_condition(expr, line_no)
        if cond is not None:
            self.conditions[var_name] = cond
            return

    def _parse_input(self, var_name: str, expr: str, line_no: int) -> None:
        """Parse input.int(14, title='Period') or input.float(2.0, ...) parameter."""
        # Extract default value (first argument)
        args_match = re.search(r"input(?:\.\w+)?\((.*)\)", expr)
        if not args_match:
            return

        args_str = args_match.group(1).strip()
        first_arg = args_str.split(",")[0].strip()

        p_type = "int"
        def_val: Any = 14
        if "input.float" in expr or "." in first_arg:
            p_type = "float"
            try:
                def_val = float(first_arg)
            except ValueError:
                def_val = 1.0
        elif "input.bool" in expr or first_arg.lower() in ("true", "false"):
            p_type = "bool"
            def_val = first_arg.lower() == "true"
        elif "input.string" in expr or first_arg.startswith('"') or first_arg.startswith("'"):
            p_type = "string"
            def_val = first_arg.strip("\"'")
        else:
            try:
                def_val = int(first_arg)
            except ValueError:
                def_val = 14

        title_m = re.search(r'title\s*=\s*["\']([^"\']+)["\']', args_str)
        title = title_m.group(1) if title_m else var_name

        self.parameters[var_name] = PineParameter(
            name=var_name,
            param_type=p_type,
            default_value=def_val,
            title=title,
        )

    def _parse_indicator_assignment(self, var_name: str, expr: str, line_no: int) -> None:
        """Parse technical indicator call e.g. ta.sma(close, 14), ta.rsi(close, len)."""
        m = re.search(r"ta\.(sma|ema|rsi|macd|bb|atr|stoch)\((.*?)\)", expr)
        if not m:
            return

        fn = m.group(1).lower()
        args = [a.strip() for a in m.group(2).split(",") if a.strip()]

        source = "close"
        length: int | str = 14
        params: dict[str, Any] = {}

        if fn in ("sma", "ema"):
            # ta.sma(source, length)
            if len(args) >= 1:
                source = args[0]
            if len(args) >= 2:
                length = self._parse_length_arg(args[1])
        elif fn == "rsi":
            # ta.rsi(source, length)
            if len(args) >= 1:
                source = args[0]
            if len(args) >= 2:
                length = self._parse_length_arg(args[1])
        elif fn == "atr":
            # ta.atr(length)
            if len(args) >= 1:
                length = self._parse_length_arg(args[0])
        elif fn == "bb":
            # ta.bb(source, length, mult)
            if len(args) >= 1:
                source = args[0]
            if len(args) >= 2:
                length = self._parse_length_arg(args[1])
            if len(args) >= 3:
                try:
                    params["mult"] = float(args[2])
                except ValueError:
                    params["mult"] = 2.0
        elif fn == "macd":
            # ta.macd(source, fast, slow, signal)
            if len(args) >= 1:
                source = args[0]
            if len(args) >= 2:
                params["fast"] = self._parse_length_arg(args[1])
            if len(args) >= 3:
                params["slow"] = self._parse_length_arg(args[2])
            if len(args) >= 4:
                params["signal"] = self._parse_length_arg(args[3])

        indicator = PineIndicator(
            id=var_name,
            fn=fn,  # type: ignore
            source=source,
            length=length,
            params=params,
        )
        self.indicators[var_name] = indicator
        self.indicator_vars.add(var_name)

    def _parse_length_arg(self, arg: str) -> int | str:
        """Parse length argument as either integer literal or parameter name."""
        try:
            return int(arg)
        except ValueError:
            return arg.strip()

    def _try_parse_condition(self, expr: str, line_no: int) -> PineCondition | None:
        """Attempt to parse expression as a condition if it contains comparison or crossover."""
        try:
            return self._parse_condition_expr(expr, line_no, depth=0)
        except PineSecurityViolation:
            raise
        except Exception:
            return None

    def _parse_condition_expr(self, expr: str, line_no: int, depth: int = 0) -> PineCondition:
        """
        Recursive condition parser with depth tracking (Gate 2).
        Supports:
          - ta.crossover(a, b)
          - ta.crossunder(a, b)
          - binary comparisons (>, <, >=, <=, ==, !=)
          - logical composition ('and', 'or', 'not')
        """
        if depth > MAX_EXPR_DEPTH:
            raise PineRecursionLimitExceeded(
                f"Expression nesting depth exceeded safe threshold of {MAX_EXPR_DEPTH} on line {line_no}."
            )

        expr = expr.strip()
        # Remove surrounding outer parentheses if balanced
        if expr.startswith("(") and expr.endswith(")"):
            inner = expr[1:-1].strip()
            # Verify they are truly balanced
            if self._is_balanced(inner):
                return self._parse_condition_expr(inner, line_no, depth + 1)

        # 1. Crossover / Crossunder builtins
        m_co = re.match(r"ta\.(crossover|crossunder)\((.*?)\)", expr)
        if m_co:
            op_name = m_co.group(1)
            args = [a.strip() for a in m_co.group(2).split(",")]
            if len(args) != 2:
                raise PineSyntaxError(f"ta.{op_name} requires 2 arguments, got {len(args)}", line_no)
            return PineCondition(op=op_name, left=args[0], right=args[1])  # type: ignore

        # 2. Logical 'or' (lowest precedence)
        tokens_or = self._split_top_level(expr, " or ")
        if len(tokens_or) > 1:
            sub = [self._parse_condition_expr(t, line_no, depth + 1) for t in tokens_or]
            return PineCondition(op="or", sub_conditions=sub)

        # 3. Logical 'and'
        tokens_and = self._split_top_level(expr, " and ")
        if len(tokens_and) > 1:
            sub = [self._parse_condition_expr(t, line_no, depth + 1) for t in tokens_and]
            return PineCondition(op="and", sub_conditions=sub)

        # 4. Logical 'not'
        if expr.startswith("not "):
            inner = expr[4:].strip()
            sub_c = self._parse_condition_expr(inner, line_no, depth + 1)
            return PineCondition(op="not", sub_conditions=[sub_c])

        # 5. Relational operators: >=, <=, ==, !=, >, <
        for op in (">=", "<=", "==", "!=", ">", "<"):
            if op in expr:
                parts = self._split_top_level(expr, op)
                if len(parts) == 2:
                    left_val = self._parse_operand(parts[0].strip())
                    right_val = self._parse_operand(parts[1].strip())
                    return PineCondition(op=op, left=left_val, right=right_val)  # type: ignore

        # 6. Single identifier referring to a previously defined condition
        if expr in self.conditions:
            return self.conditions[expr]

        # 7. Fallback: single identifier/boolean
        return PineCondition(op="==", left=expr, right=True)

    def _parse_operand(self, token: str) -> Any:
        """Parse operand as float, int, bool, or identifier string."""
        if token.lower() == "true":
            return True
        if token.lower() == "false":
            return False
        try:
            return int(token)
        except ValueError:
            try:
                return float(token)
            except ValueError:
                return token

    def _is_balanced(self, s: str) -> bool:
        """Check if parentheses in substring are balanced."""
        cnt = 0
        for ch in s:
            if ch == "(":
                cnt += 1
            elif ch == ")":
                cnt -= 1
                if cnt < 0:
                    return False
        return cnt == 0

    def _split_top_level(self, expr: str, sep: str) -> list[str]:
        """Split expression by separator only at top-level (outside parentheses)."""
        tokens: list[str] = []
        current: list[str] = []
        depth = 0
        i = 0
        n = len(expr)
        sep_len = len(sep)

        while i < n:
            ch = expr[i]
            if ch == "(":
                depth += 1
                current.append(ch)
                i += 1
            elif ch == ")":
                depth -= 1
                current.append(ch)
                i += 1
            elif depth == 0 and expr[i : i + sep_len] == sep:
                tokens.append("".join(current).strip())
                current = []
                i += sep_len
            else:
                current.append(ch)
                i += 1

        if current:
            tokens.append("".join(current).strip())
        return tokens

    def _parse_strategy_entry(
        self, line: str, line_no: int, active_if_cond: PineCondition | None
    ) -> None:
        """Parse strategy.entry('id', strategy.long/strategy.short, when=...)."""
        m = re.search(r"strategy\.entry\((.*?)\)", line)
        if not m:
            return

        args = [a.strip() for a in self._split_top_level(m.group(1), ",")]
        if not args:
            return

        order_id = args[0].strip("\"'")
        direction = "buy"
        if len(args) > 1:
            dir_str = args[1].lower()
            if "strategy.short" in dir_str:
                direction = "sell"

        # Check 'when' parameter or enclosing 'if'
        condition: PineCondition | None = active_if_cond
        for a in args[2:]:
            if a.startswith("when=") or a.startswith("when ="):
                when_expr = a.split("=", 1)[1].strip()
                condition = self._parse_condition_expr(when_expr, line_no)

        if condition is None:
            # Default unconditional trigger
            condition = PineCondition(op="==", left=True, right=True)

        self.entries.append(
            PineOrderRule(
                id=order_id,
                action=direction,  # type: ignore
                condition=condition,
            )
        )

    def _parse_strategy_close(
        self, line: str, line_no: int, active_if_cond: PineCondition | None
    ) -> None:
        """Parse strategy.close('id', when=...)."""
        m = re.search(r"strategy\.close\((.*?)\)", line)
        if not m:
            return

        args = [a.strip() for a in self._split_top_level(m.group(1), ",")]
        order_id = args[0].strip("\"'")

        condition: PineCondition | None = active_if_cond
        for a in args[1:]:
            if a.startswith("when=") or a.startswith("when ="):
                when_expr = a.split("=", 1)[1].strip()
                condition = self._parse_condition_expr(when_expr, line_no)

        if condition is None:
            condition = PineCondition(op="==", left=True, right=True)

        self.exits.append(
            PineOrderRule(
                id=f"close_{order_id}",
                action="close",
                condition=condition,
            )
        )

    def _parse_strategy_exit(
        self, line: str, line_no: int, active_if_cond: PineCondition | None
    ) -> None:
        """Parse strategy.exit('exit_id', 'entry_id', stop=..., limit=...)."""
        m = re.search(r"strategy\.exit\((.*?)\)", line)
        if not m:
            return

        args = [a.strip() for a in self._split_top_level(m.group(1), ",")]
        exit_id = args[0].strip("\"'")
        entry_id = args[1].strip("\"'") if len(args) > 1 else exit_id

        sl_pct = None
        tp_pct = None
        sl_pts = None
        tp_pts = None

        for a in args[2:]:
            if "loss=" in a:
                # points or percentage
                val = float(a.split("=")[1].strip())
                sl_pts = val
            elif "profit=" in a:
                val = float(a.split("=")[1].strip())
                tp_pts = val
            elif "stop=" in a:
                val = float(a.split("=")[1].strip())
                sl_pts = val
            elif "limit=" in a:
                val = float(a.split("=")[1].strip())
                tp_pts = val

        cond = active_if_cond or PineCondition(op="==", left=True, right=True)
        self.exits.append(
            PineOrderRule(
                id=exit_id,
                action="close",
                condition=cond,
                stop_loss_pct=sl_pct,
                take_profit_pct=tp_pct,
                stop_loss_pts=sl_pts,
                take_profit_pts=tp_pts,
            )
        )


def parse_pine(script: str) -> PineRuleIR:
    """Convenience helper to parse raw Pine Script v5 code into a PineRuleIR instance."""
    parser = PineParser(script)
    return parser.parse()
