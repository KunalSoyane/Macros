"""core/learner/constraints.py - Cross-parameter constraint checker.

Validates PARAM_CONSTRAINTS expressions before any parameter write to prevent
deadlocking configurations (e.g. sl_multiplier >= tp_multiplier).
"""

from __future__ import annotations

import logging
import operator
import re

logger = logging.getLogger(__name__)

_OPS = {
    "<": operator.lt,
    ">": operator.gt,
    "<=": operator.le,
    ">=": operator.ge,
    "==": operator.eq,
    "!=": operator.ne,
}

_EXPR_RE = re.compile(r"^(\w+)\s*(<|>|<=|>=|==|!=)\s*(\w+(?:\.\d+)?)$")


class ConstraintChecker:
    """Validates runtime parameter dictionaries against named relational constraints."""

    def __init__(self, constraints: dict[str, str] | None = None) -> None:
        self.constraints = constraints or {}

    def check(self, params: dict[str, float]) -> list[str]:
        """Return list of violated constraint descriptions.

        Empty list means all constraints are satisfied.
        """
        violations: list[str] = []
        for name, expr in self.constraints.items():
            m = _EXPR_RE.match(expr.strip())
            if not m:
                logger.warning("ConstraintChecker: cannot parse %r - skipping", expr)
                continue

            lhs_name, op_str, rhs_token = m.group(1), m.group(2), m.group(3)
            if lhs_name not in params:
                continue

            lhs = params[lhs_name]
            if rhs_token in params:
                rhs = params[rhs_token]
            else:
                try:
                    rhs = float(rhs_token)
                except ValueError:
                    continue

            op_fn = _OPS.get(op_str)
            if op_fn is not None and not op_fn(lhs, rhs):
                violations.append(f"{name}: {expr} (evaluated {lhs} {op_str} {rhs} as False)")

        return violations

