"""Unit tests for DualGateRollback in core.learner.rollback."""

from core.learner.rollback import DualGateRollback


def test_dual_gate_rollback_triggered():
    # Baseline mean R is 0.5R, tolerance is 0.35R
    # If recent 40 trades average -0.2R consistently, delta_r = -0.7R (< -0.35R)
    # and LCB_95 will be well below 0.
    rb = DualGateRollback(window=40, abs_tolerance_r=0.35)
    r_series = [-0.2] * 40

    decision = rb.evaluate(r_series, baseline_mean_r=0.5)
    assert decision.should_rollback is True
    assert decision.gate1_fired is True
    assert decision.gate2_fired is True
    assert decision.delta_r < -0.35
    assert decision.lcb_95 < 0.0


def test_dual_gate_rollback_not_triggered_healthy():
    rb = DualGateRollback(window=40, abs_tolerance_r=0.35)
    # Baseline 0.5, recent average 0.4 -> delta_r = -0.1 (> -0.35)
    r_series = [0.4] * 40

    decision = rb.evaluate(r_series, baseline_mean_r=0.5)
    assert decision.should_rollback is False
    assert decision.gate1_fired is False


def test_dual_gate_rollback_insufficient_trades():
    rb = DualGateRollback(window=40, abs_tolerance_r=0.35)
    # Only 5 trades
    r_series = [-1.0] * 5

    decision = rb.evaluate(r_series, baseline_mean_r=0.5)
    assert decision.should_rollback is False
    assert "Insufficient" in decision.reason

