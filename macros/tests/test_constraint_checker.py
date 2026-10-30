"""Unit tests for core.learner.constraints."""

from core.learner.constraints import ConstraintChecker


def test_constraint_checker_valid():
    constraints = {
        "sl_lt_tp": "sl_multiplier < tp_multiplier",
        "sizing_positive": "sizing_multiplier > 0",
    }
    checker = ConstraintChecker(constraints)
    params = {
        "sl_multiplier": 1.0,
        "tp_multiplier": 2.0,
        "sizing_multiplier": 1.5,
    }
    violations = checker.check(params)
    assert len(violations) == 0


def test_constraint_checker_violation():
    constraints = {
        "sl_lt_tp": "sl_multiplier < tp_multiplier",
        "sizing_positive": "sizing_multiplier > 0",
    }
    checker = ConstraintChecker(constraints)
    # SL is greater than TP
    params = {
        "sl_multiplier": 3.0,
        "tp_multiplier": 2.0,
        "sizing_multiplier": -0.5,
    }
    violations = checker.check(params)
    assert len(violations) == 2
    assert any("sl_lt_tp" in v for v in violations)
    assert any("sizing_positive" in v for v in violations)


def test_constraint_checker_missing_param_skipped():
    constraints = {
        "sl_lt_tp": "sl_multiplier < tp_multiplier",
    }
    checker = ConstraintChecker(constraints)
    # tp_multiplier is missing
    params = {
        "sl_multiplier": 1.0,
    }
    violations = checker.check(params)
    assert len(violations) == 0

