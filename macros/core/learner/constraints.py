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

        # Phase C5: Minimum RR >= 2.0 invariant
        sl_val = params.get("sl_multiplier", params.get("atr_sl_mult"))
        tp_val = params.get("tp_multiplier", params.get("atr_tp_mult"))
        if sl_val is not None and tp_val is not None and sl_val > 0:
            if tp_val < 2.0 * sl_val - 1e-6:
                violations.append(
                    f"rr_ge_2: tp ({tp_val}) must be >= 2.0 * sl ({sl_val})"
                )

        return violations

