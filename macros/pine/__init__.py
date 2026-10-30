"""
macros/pine — Sandboxed Pine Script Declarative Converter & Engine.

Phase 11 implementation:
  - Declarative JSON Rule Intermediate Representation (IR)
  - Recursive-descent sandboxed parser with AST depth & payload limits
  - In-memory vectorized rule evaluator
  - Native BaseStrategy adapter for BacktestEngine execution
"""

from pine.errors import (
    PineError,
    PineRecursionLimitExceeded,
    PineSecurityViolation,
    PineSizeLimitExceeded,
    PineSyntaxError,
    PineUnsupportedFeatureError,
)
from pine.interpreter import PineInterpreter
from pine.parser import PineParser, parse_pine
from pine.schema import (
    PineCondition,
    PineIndicator,
    PineOrderRule,
    PineParameter,
    PineRuleIR,
)
from pine.strategy import PineStrategy

__all__ = [
    "PineError",
    "PineSecurityViolation",
    "PineSizeLimitExceeded",
    "PineRecursionLimitExceeded",
    "PineSyntaxError",
    "PineUnsupportedFeatureError",
    "PineRuleIR",
    "PineParameter",
    "PineIndicator",
    "PineCondition",
    "PineOrderRule",
    "PineParser",
    "parse_pine",
    "PineInterpreter",
    "PineStrategy",
]
