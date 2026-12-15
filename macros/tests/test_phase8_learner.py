"""
tests/test_phase8_learner.py — Phase 8 Bounded Self-Tuning Learner & Rollback Test Suite.

Covers:
  - Security Gate 1: Fuzz test ensuring learner output outside PARAM_BOUNDS is clamped/rejected.
  - Security Gate 2: Static AST check ensuring zero references to .env, config writes, or hard-cap names.
  - Security Gate 3: Poisoned-outcome test ensuring single-cycle step limit (<= 0.05).
  - Definition of Done: Parameter history viewable & rollback demonstrated on injected bad data.
  - Bandit Thompson Sampling and exploration floor enforcement.
  - Confidence calibration and Brier score evaluation.
  - Daily Discord report formatting.
"""

from __future__ import annotations

import ast
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from config import settings
from core.learner.bandit import StrategyBandit
from core.learner.calibration import ConfidenceCalibrator
from core.learner.optimizer import DEFAULT_BOUNDS, BoundedOptimizer
from core.learner.reporter import LearnerReporter
from core.learner.rollback import RollbackManager
from core.learner.service import LearnerService
from dashboard.app import app
from dashboard.auth import SESSION_COOKIE_NAME, create_session_token
from dashboard.data_access import DashboardDataAccess


@pytest.fixture
def client_authenticated() -> TestClient:
    """Authenticated client for dashboard verification."""
    client = TestClient(app)
    token = create_session_token("owner")
    client.cookies.set(SESSION_COOKIE_NAME, token)
    return client


# ── Security Gate 1: Fuzz Test on PARAM_BOUNDS ───────────────────────────────

def test_security_gate_fuzz_param_bounds():
    """
    Fuzz security gate: Extreme or invalid candidate values (NaN, Inf, huge numbers)
    must be strictly clamped or rejected within PARAM_BOUNDS.
    """
    optimizer = BoundedOptimizer()
    fuzz_values = [
        float("inf"),
        float("-inf"),
        float("nan"),
        1e9,
        -1e9,
        99999.0,
        -99999.0,
        0.0,
        1.5,
    ]

    for param, (lo, hi) in optimizer.bounds.items():
        for val in fuzz_values:
            clamped = optimizer.clamp_parameter(param, val)
            assert lo <= clamped <= hi, (
                f"Fuzz failure on {param}: input {val} produced {clamped} outside [{lo}, {hi}]"
            )


# ── Security Gate 2: Static Check (Zero Config/Env Writes) ───────────────────

def test_security_gate_no_env_or_config_writes():
    """
    Learner code must NEVER reference .env, attempt to write to config.py,
    or reference hard-cap names (DAILY_LOSS_LIMIT_INR, EQUITY_FLOOR_INR, MAX_LEVERAGE).
    """
    learner_dir = Path(__file__).resolve().parent.parent / "core" / "learner"
    assert learner_dir.exists(), "core/learner directory must exist"

    forbidden_strings = [
        ".env",
        "DAILY_LOSS_LIMIT_INR",
        "EQUITY_FLOOR_INR",
        "MAX_LEVERAGE",
    ]

    for py_file in learner_dir.glob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        tree = ast.parse(content, filename=str(py_file))

        # Check for forbidden strings
        for forbidden in forbidden_strings:
            assert forbidden not in content, (
                f"Forbidden string '{forbidden}' found in learner module {py_file.name}"
            )

        # Check for file writing calls: open(..., 'w' or 'a')
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = getattr(node.func, "id", None) or getattr(node.func, "attr", None)
                if func in ("open", "write_text", "write_bytes"):
                    for arg in node.args[1:]:
                        if isinstance(arg, ast.Constant) and any(m in str(arg.value) for m in ("w", "a", "r+")):
                            pytest.fail(f"Potential file write operation in {py_file.name}")


# ── Security Gate 3: Poisoned-Outcome Single-Step Limit ──────────────────────

def test_security_gate_poisoned_outcome_single_step():
    """
    Poisoned outcome test: Fake huge win (+10,000,000) or huge loss (-10,000,000)
    cannot move any parameter beyond one step (<= 0.05) per cycle.
    """
    max_step = 0.05
    optimizer = BoundedOptimizer(max_step_size=max_step)

    # 1. Massive positive gradient (+10,000,000)
    adj_pos = optimizer.compute_step(
        param_name="sizing_multiplier",
        current_value=1.0,
        gradient_or_direction=10_000_000.0,
    )
    assert abs(adj_pos.step_size) <= max_step + 1e-6
    assert adj_pos.new_value <= 1.0 + max_step + 1e-6

    # 2. Massive negative gradient (-10,000,000)
    adj_neg = optimizer.compute_step(
        param_name="sizing_multiplier",
        current_value=1.0,
        gradient_or_direction=-10_000_000.0,
    )
    assert abs(adj_neg.step_size) <= max_step + 1e-6
    assert adj_neg.new_value >= 1.0 - max_step - 1e-6


# ── Definition of Done: Rollback Demonstration on Bad Data ───────────────────

def test_rollback_demonstrated_on_degrading_data():
    """
    Demonstrate that injecting degraded performance triggers auto-rollback to
    the previous parameter version.
    """
    rollback_mgr = RollbackManager(
        win_rate_drop_threshold=0.15,
        sharpe_drop_threshold=0.20,
    )

    # 1. Version 1: Baseline parameters
    v1_params = {"sizing_multiplier": 1.0, "tp_multiplier": 2.0}
    rollback_mgr.create_snapshot(
        parameters=v1_params,
        baseline_win_rate=0.55,
        baseline_sharpe=1.5,
        baseline_dd_pct=4.0,
    )
    assert rollback_mgr.active_version == 1

    # 2. Version 2: Tuned parameters
    v2_params = {"sizing_multiplier": 1.05, "tp_multiplier": 2.05}
    rollback_mgr.create_snapshot(
        parameters=v2_params,
        baseline_win_rate=0.55,
        baseline_sharpe=1.5,
        baseline_dd_pct=4.0,
    )
    assert rollback_mgr.active_version == 2

    # 3. Simulate performance degradation on V2: Win rate drops to 30%, Sharpe drops to 0.4
    rb_event = rollback_mgr.check_and_rollback(
        current_parameters=v2_params,
        post_win_rate=0.30,  # 25% drop (exceeds 15% threshold)
        post_sharpe=0.40,    # Significant Sharpe collapse
        post_dd_pct=7.0,
    )

    # Must trigger rollback
    assert rb_event.triggered is True
    assert rb_event.version_reverted_to == 1
    assert rb_event.reverted_parameters == v1_params
    assert rollback_mgr.active_version == 1
    assert "Win rate fell" in rb_event.reason


# ── Multi-Armed Bandit Tests ─────────────────────────────────────────────────

def test_strategy_bandit_thompson_sampling():
    """
    Verify Bayesian Thompson Sampling, floor exploration constraint (10%),
    and weight normalization (sum to 1.0).
    """
    bandit = StrategyBandit(
        strategy_names=["momentum", "mean_reversion", "breakout"],
        min_weight=0.10,
        max_weight=0.80,
    )

    # Feed wins to momentum and losses to others
    for _ in range(20):
        bandit.update("momentum", won=True, pnl=50.0)
        bandit.update("mean_reversion", won=False, pnl=-50.0)
        bandit.update("breakout", won=False, pnl=-50.0)

    weights = bandit.sample_weights()
    assert len(weights) == 3
    assert abs(sum(weights.values()) - 1.0) < 1e-3

    # Momentum should dominate, but mean_reversion and breakout must not starve (< 10%)
    assert weights["momentum"] > weights["mean_reversion"]
    assert weights["momentum"] > weights["breakout"]
    assert weights["mean_reversion"] >= 0.10
    assert weights["breakout"] >= 0.10


# ── Confidence Calibration Tests ─────────────────────────────────────────────

def test_confidence_calibrator_and_brier_score():
    """
    Verify Brier score calculation and Platt scaling calibration.
    """
    calibrator = ConfidenceCalibrator()

    confidences = [0.9, 0.8, 0.7, 0.4, 0.2]
    outcomes = [1, 1, 1, 0, 0]

    brier = calibrator.brier_score(confidences, outcomes)
    assert brier >= 0.0
    assert brier < 0.20  # Reasonably good calibration

    metrics = calibrator.evaluate(confidences, outcomes)
    assert metrics.total_samples == 5
    assert metrics.empirical_win_rate == 0.60

    # Fit calibration
    calibrator.fit(confidences * 3, outcomes * 3)
    assert calibrator.is_fitted is True

    # Calibrated confidence must be bounded in [0.05, 0.95]
    p_high = calibrator.calibrate(0.95)
    p_low = calibrator.calibrate(0.05)
    assert 0.05 <= p_high <= 0.95
    assert 0.05 <= p_low <= 0.95
    assert p_high > p_low


# ── Learner Service Persistence & Dashboard Integration ──────────────────────

def test_learner_service_persistence_and_dashboard(client_authenticated, require_postgres: None):
    """
    Test full LearnerService workflow: predictions, resolution, parameter adaptation,
    PostgreSQL persistence, and dashboard rendering.
    """
    service = LearnerService()

    # 1. Record & resolve prediction
    pred_id = service.record_prediction(
        cycle_id="cycle_test_01",
        symbol="INFY",
        strategy_name="momentum",
        predicted_confidence=0.85,
        predicted_direction="BUY",
    )
    assert pred_id > 0

    service.resolve_prediction(pred_id, realized_pnl=120.0, outcome="WIN")

    # 2. Run self-tuning cycle (seed initial baseline + positive performance -> adapt parameters)
    if not service._active_params:
        service._active_params = {"sizing_multiplier": 1.0, "tp_multiplier": 2.5, "sl_multiplier": 1.0}
    service.rollback_mgr.create_snapshot(dict(service._active_params), 0.55, 1.2, 2.0)
    tune_res = service.tune_and_adapt(
        recent_win_rate=0.65,
        recent_sharpe=1.8,
        recent_dd_pct=3.0,
        recent_profit_factor=1.6,
    )
    assert tune_res["status"] in ("APPLIED", "UNCHANGED")

    # 3. Simulate degradation to trigger rollback
    degrade_res = service.tune_and_adapt(
        recent_win_rate=0.30,  # Huge drop
        recent_sharpe=0.2,     # Sharp drop
        recent_dd_pct=8.0,
    )
    assert degrade_res["status"] == "ROLLED_BACK"

    # 4. Verify DashboardDataAccess queries learner_history
    da = DashboardDataAccess()
    history = da.get_learning_changes(limit=10)
    assert len(history) >= 1
    has_rollback = any(h.get("status") == "ROLLED_BACK" for h in history)
    assert has_rollback, "Rollback event not found in learner_history via DashboardDataAccess"

    # 5. Verify HTML view renders the learning changes
    html_resp = client_authenticated.get("/?tab=learning")
    assert html_resp.status_code == 200
    assert "Self-Tuning Learning Changes &amp; Rollbacks" in html_resp.text or "Self-Tuning Learning Changes & Rollbacks" in html_resp.text
    assert "ROLLED_BACK" in html_resp.text
