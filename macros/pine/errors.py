"""
macros/pine/errors.py — Exception hierarchy for Pine Script converter and engine.
"""

from __future__ import annotations


class PineError(Exception):
    """Base exception for all Pine converter errors."""

    pass


class PineSecurityViolation(PineError):
    """Raised when a script contains forbidden patterns or breaches security gates."""

    pass


class PineSizeLimitExceeded(PineSecurityViolation):
    """Raised when the script input size exceeds payload bounds (max 64 KB, max 1000 lines)."""

    pass


class PineRecursionLimitExceeded(PineSecurityViolation):
    """Raised when expression nesting depth exceeds safe limits (max 20 levels)."""

    pass


class PineSyntaxError(PineError):
    """Raised when a script contains invalid Pine syntax within the supported subset."""

    def __init__(self, message: str, line_no: int | None = None) -> None:
        self.line_no = line_no
        prefix = f"Line {line_no}: " if line_no is not None else ""
        super().__init__(f"{prefix}{message}")


class PineUnsupportedFeatureError(PineError):
    """Raised when a script references a Pine feature outside the supported v1 subset."""

    def __init__(self, feature: str, line_no: int | None = None, hint: str = "") -> None:
        self.feature = feature
        self.line_no = line_no
        self.hint = hint
        loc = f" on line {line_no}" if line_no is not None else ""
        msg = f"Unsupported Pine Script feature '{feature}'{loc}."
        if hint:
            msg += f" {hint}"
        super().__init__(msg)
