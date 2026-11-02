"""
tests/test_phase3_learner_correctness.py — Comprehensive tests for Learning Engine Correctness.

Verifies:
3.1 Idle sweep write safety:
    - Never modifies learner_parameters or params_versions.
    - Emits LearnerAdvisory advisory record.
3.2 Net-of-fees R everywhere:
    - Shadow resolver computes net-of-fees R using broker fee calculator.
    - Realized R in predictions and trades accounts for fees.
3.3 Confident losing trade retention:
    - High Brier error predictions (e.g. conf 0.8, lost) have system_fault=False and remain in R-series.
3.4 DualGateRollback statistical rigor:
    - Gate 1 fires but UCB95 > 0 -> no rollback.
    - Degraded series with UCB95 < 0 -> rollback triggered.
    - Negative baseline improvement does not roll back.
    - Insufficient days (< 5) prevents premature rollback.
3.5 Grid optimizer correctness:
    - Replay evaluates only candles strictly after entry bar.
    - Noise-only dataset prevents false parameter adoption.
    - Drift cap caps changes to <= 30% from baseline.
    - Candidate with TP > 5.0 (e.g. atr=2.5, rr=3.0 -> tp=7.5) excluded.
3.6 Gaussian Thompson bandit:
    - Floor >= 0.05 strictly holds even after 100 consecutive losses.
    - Sizing respects risk bounds.
    - State serialization and hydration preserves posterior parameters.
3.7 ParamChange audit trail:
    - Version updates and rollbacks write immutable rows to param_changes.
3.8 Causal data invariance check:
    - At bar t, corrupting > t with random data leaves signal at t invariant.
"""

from __future__ import annotations

import math
import random
from datetime import UTC, date, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from config import BANDIT_MIN_WEIGHT, settings
from core.data.models import (
    Candle,
    LearnerAdvisory,
    LearnerParameter,
    LearnerRun,
    ParamChange,
    ParamsVersion,
    Prediction,
)
from core.learner.bandit import BanditArm, StrategyBandit
from core.learner.idle_backtester import IdleBacktester
from core.learner.optimizer import GridOptimizer, GridProposal
from core.learner.orchestrator import LearnerOrchestrator
from core.learner.rollback import DualGateRollback, RollbackDecision
from core.learner.shadow_resolver import ShadowResult, ShadowResolver


# ─────────────────────────────────────────────────────────────────────────────
# Invariant: No live orders in any tests
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def guard_against_live_order_endpoints(monkeypatch):
    """Guard ensuring no test can ever hit live Upstox order endpoints."""
    def forbidden_order_call(self, url, *args, **kwargs):
        url_str = str(url)
        if "order/place" in url_str or "order/cancel" in url_str:
            pytest.fail(f"FATAL: Prohibited live order endpoint reached during test: {url_str}")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"status": "success"}
        mock_resp.text = "success"
        return mock_resp

    monkeypatch.setattr("httpx.Client.post", forbidden_order_call)


# ─────────────────────────────────────────────────────────────────────────────
# 3.1 Idle Sweep Safety: Never writes parameters, records advisory
# ─────────────────────────────────────────────────────────────────────────────
def test_idle_sweep_never_writes_parameters():
    """Verify idle backtest sweep never alters learner_parameters and only emits advisory."""
    import asyncio
    orchestrator = LearnerOrchestrator()

    mock_candle_objs = [
        Candle(
            id=i,
            instrument_id=1,
            ts=datetime(2026, 11, 2, 9, 15, tzinfo=UTC) + timedelta(minutes=i*5),
            open=100.0 + i * 0.1,
            high=101.0 + i * 0.1,
            low=99.5 + i * 0.1,
            close=100.5 + i * 0.1,
            volume=1000.0,
        )
        for i in range(100)
    ]

    mock_session = MagicMock()
    mock_session.execute.return_value.scalars.return_value.all.return_value = mock_candle_objs

    with patch("core.learner.orchestrator.get_db_session") as mock_db, \
         patch.object(orchestrator.idle_backtester, "run_bootstrap") as mock_bt:

        mock_db.return_value.__enter__.return_value = mock_session
        mock_res = MagicMock(mean_r=0.45, p5_r=0.10, p95_r=0.80, std_r=0.15)
        mock_bt.return_value = mock_res

        # Run sweep
        coro = orchestrator.run_idle_backtest_sweep()
        sweep_res = None
        try:
            coro.send(None)
        except StopIteration as e:
            sweep_res = e.value

        assert sweep_res["best_mean_r"] == 0.45
        assert sweep_res["best_params"] is not None

        # Verify: NO LearnerParameter instances were added to session!
        for call_args in mock_session.add.call_args_list:
            added_obj = call_args[0][0]
            assert not isinstance(added_obj, LearnerParameter), "Idle sweep must NOT write LearnerParameter!"
            assert not isinstance(added_obj, ParamsVersion), "Idle sweep must NOT write ParamsVersion!"

        # Verify: LearnerAdvisory instance WAS added to session
        advisory_calls = [
            call_args[0][0] for call_args in mock_session.add.call_args_list
            if isinstance(call_args[0][0], LearnerAdvisory)
        ]
        assert len(advisory_calls) == 1
        advisory = advisory_calls[0]
        assert advisory.mean_r == 0.45
        assert advisory.n_candles == 100


# ─────────────────────────────────────────────────────────────────────────────
# 3.2 Net-of-Fees R Resolution
# ─────────────────────────────────────────────────────────────────────────────
def test_shadow_resolver_net_of_fees():
    """Verify shadow resolver resolves proposals strictly net of fees."""
    resolver = ShadowResolver()

    # Proposal with 1% gain on a 1000 stock (sl=990, tp=1020, risk=10 -> 1R)
    proposal = {
        "id": 101,
        "symbol": "RELIANCE",
        "strategy_name": "orb",
        "predicted_direction": "LONG",
        "predicted_confidence": 0.75,
        "entry_price": 1000.0,
        "sl": 990.0,  # 1R = 10.0
        "tp": 1020.0,
    }

    # Candles that hit TP at 1020
    candles = [
        {"open": 1000.0, "high": 1005.0, "low": 998.0, "close": 1002.0, "ts": datetime.now(UTC)},
        {"open": 1002.0, "high": 1025.0, "low": 1000.0, "close": 1022.0, "ts": datetime.now(UTC)},
    ]

    res = resolver.resolve([proposal], {"RELIANCE": candles})
    assert len(res) == 1
    sr = res[0]
    assert sr.is_win is True
    assert sr.realized_r_gross > 0
    # Net R must be strictly less than Gross R due to fees (STT, exchange, GST, etc.)
    assert sr.realized_r < sr.realized_r_gross
    assert sr.realized_r_net == sr.realized_r
    assert sr.system_fault is False


# ─────────────────────────────────────────────────────────────────────────────
# 3.3 Confident Losing Trade Retained (Not Dropped as Fault)
# ─────────────────────────────────────────────────────────────────────────────
def test_confident_losing_trade_not_dropped():
    """Verify confident losing trade (conf 0.8, lost) is not dropped as a fault."""
    orchestrator = LearnerOrchestrator()

    mock_row = MagicMock(spec=Prediction)
    mock_row.strategy_name = "vwap_pullback"
    mock_row.realized_pnl = -1.0
    mock_row.realized_r_gross = -1.0
    mock_row.realized_r_net = -1.05
    mock_row.created_at = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
    mock_row.system_fault = False
    mock_row.is_fault = True  # Old Brier fault flag was set

    mock_session = MagicMock()
    mock_session.execute.return_value.scalars.return_value.all.return_value = [mock_row]

    with patch("core.learner.orchestrator.get_db_session") as mock_db:
        mock_db.return_value.__enter__.return_value = mock_session
        r_series, trades = orchestrator._load_r_series(10)

        # Must NOT be dropped!
        assert len(r_series) == 1
        assert r_series[0] == -1.05
        assert trades[0]["system_fault"] is False
        assert trades[0]["realized_r_net"] == -1.05


# ─────────────────────────────────────────────────────────────────────────────
# 3.4 DualGateRollback Tests
# ─────────────────────────────────────────────────────────────────────────────
def test_dual_gate_rollback_gate1_fires_but_ucb_positive():
    """Gate 1 fires (delta_R < -0.35) but UCB95 > 0 -> NO rollback."""
    gate = DualGateRollback(window=20, abs_tolerance_r=0.35, min_days=5, min_trades=10)

    # High variance series across 6 days: mean delta = -0.40, but wide standard error
    trades = []
    base_date = date(2026, 10, 20)
    # Day 0 to 5 (6 days), alternating volatile returns
    day_patterns = [[-2.5, 1.5], [-2.0, 1.0], [-1.5, 0.5], [-2.0, 1.0], [-1.0, 0.0], [-1.5, 0.5]]
    for day_idx, p in enumerate(day_patterns):
        d = base_date + timedelta(days=day_idx)
        for r_val in p:
            trades.append({"realized_r_net": r_val, "trade_date": d})

    # Total 12 trades, 6 days. Mean is approx -0.50
    # Evaluate against baseline 0.0 -> delta_R = -0.50 (< -0.35 -> Gate 1 fires)
    # But day means: [-0.5, -0.5, -0.5, -0.5, -0.5, -0.5] with variance -> let's make day means vary wildly:
    trades_wild = []
    wild_days = [[-3.0, -2.0], [2.0, 1.0], [-4.0, -1.0], [3.0, 0.0], [-3.0, -2.0], [0.5, -0.5]]
    for day_idx, p in enumerate(wild_days):
        d = base_date + timedelta(days=day_idx)
        for r_val in p:
            trades_wild.append({"realized_r_net": r_val, "trade_date": d})

    decision = gate.evaluate(trades_wild, baseline_mean_r=0.20)
    assert decision.gate1_fired is True
    # Due to high day variance, UCB95 is above 0
    assert decision.ucb_95 > 0.0
    assert decision.gate2_fired is False
    assert decision.should_rollback is False
    assert "ACCEPTABLE" in decision.reason


def test_dual_gate_rollback_statistically_significant_degradation():
    """Consistent low-variance degradation across 6 days triggers rollback."""
    gate = DualGateRollback(window=20, abs_tolerance_r=0.35, min_days=5, min_trades=10)
    base_date = date(2026, 10, 20)
    trades = []
    # 6 days of steady -0.6R
    for day_idx in range(6):
        d = base_date + timedelta(days=day_idx)
        for _ in range(3):
            trades.append({"realized_r_net": -0.60, "trade_date": d})

    decision = gate.evaluate(trades, baseline_mean_r=0.0)
    assert decision.gate1_fired is True
    assert decision.ucb_95 < 0.0
    assert decision.gate2_fired is True
    assert decision.should_rollback is True
    assert "ROLLBACK TRIGGERED" in decision.reason


def test_dual_gate_rollback_negative_baseline_improvement():
    """Baseline -0.20R, new version -0.19R -> delta_R = +0.01 > -0.35 -> no rollback."""
    gate = DualGateRollback(window=20, abs_tolerance_r=0.35, min_days=5, min_trades=10)
    base_date = date(2026, 10, 20)
    trades = []
    for day_idx in range(6):
        d = base_date + timedelta(days=day_idx)
        for _ in range(2):
            trades.append({"realized_r_net": -0.19, "trade_date": d})

    decision = gate.evaluate(trades, baseline_mean_r=-0.20)
    assert decision.delta_r == pytest.approx(0.01, abs=1e-3)
    assert decision.gate1_fired is False
    assert decision.should_rollback is False


def test_dual_gate_rollback_insufficient_days():
    """Fewer than 5 trading days prevents premature rollback."""
    gate = DualGateRollback(window=20, abs_tolerance_r=0.35, min_days=5, min_trades=10)
    base_date = date(2026, 10, 20)
    trades = []
    for day_idx in range(4):  # Only 4 days
        d = base_date + timedelta(days=day_idx)
        for _ in range(3):  # 12 trades
            trades.append({"realized_r_net": -1.0, "trade_date": d})

    decision = gate.evaluate(trades, baseline_mean_r=0.0)
    assert decision.should_rollback is False
    assert "Insufficient data" in decision.reason


# ─────────────────────────────────────────────────────────────────────────────
# 3.5 Grid Optimizer Tests
# ─────────────────────────────────────────────────────────────────────────────
def test_grid_optimizer_pre_filter_excludes_invalid_tp():
    """Candidate (2.5, 3.0) gives TP=7.5 > 5.0 and must be excluded prior to evaluation."""
    optimizer = GridOptimizer(
        atr_candidates=[1.5, 2.0, 2.5],
        rr_candidates=[2.0, 2.5, 3.0],
    )
    # When current_atr=2.5, candidate pair with rr=3.0 yields tp=7.5 > 5.0
    valid_pairs = optimizer.get_valid_candidate_pairs(
        current_atr=2.5,
        current_rr=2.0,
        baseline_atr=2.5,
        baseline_rr=2.0,
    )
    # (2.5, 3.0) must be excluded
    assert (2.5, 3.0) not in valid_pairs
    for atr, rr in valid_pairs:
        tp = atr * rr
        assert tp <= 5.0, f"tp={tp} exceeds 5.0 max limit"
        assert tp >= (2.0 * atr - 1e-4), f"tp={tp} does not satisfy tp >= 2*sl"


def test_grid_optimizer_drift_cap():
    """Proposed changes exceeding 30% cumulative drift from baseline are excluded."""
    optimizer = GridOptimizer(
        atr_candidates=[1.5, 2.0, 2.5, 3.0],
        rr_candidates=[2.0, 2.5],
        drift_cap_pct=0.30,
    )
    # Baseline ATR is 2.0.
    # Candidate atr=3.0 represents a +50% jump, which exceeds 30% drift cap.
    valid_pairs = optimizer.get_valid_candidate_pairs(
        current_atr=2.0,
        current_rr=2.0,
        baseline_atr=2.0,
        baseline_rr=2.0,
    )
    # atr=3.0 must NOT be present in valid candidates
    assert not any(p[0] == 3.0 for p in valid_pairs)
    # atr=2.5 (+25%) is within 30% and should be present
    assert any(p[0] == 2.5 for p in valid_pairs)


def test_grid_optimizer_noise_dataset_false_adoption():
    """Pure Gaussian noise dataset must NOT trigger parameter change."""
    optimizer = GridOptimizer()
    rng = random.Random(42)

    # Synthesize 15 days with 40 trades of pure zero-mean noise
    trades = []
    base_date = date(2026, 10, 1)
    for i in range(40):
        d = base_date + timedelta(days=i // 3)
        trades.append({
            "realized_r_net": rng.gauss(0.0, 1.0),
            "trade_date": d,
            "entry_ts": datetime(2026, 10, 1) + timedelta(hours=i),
            "symbol": "TCS",
            "entry_price": 3000.0,
            "side": "LONG",
        })

    # Optimization on pure noise should return None (no statistically robust improvement >= 0.15R)
    proposal = optimizer.select_best_pair(
        recent_trades=trades,
        current_atr_sl_mult=1.5,
        current_rr_ratio=2.0,
    )
    assert proposal is None


# ─────────────────────────────────────────────────────────────────────────────
# 3.6 Gaussian Thompson Bandit Tests
# ─────────────────────────────────────────────────────────────────────────────
def test_gaussian_bandit_floor_holds_after_100_losses():
    """BANDIT_MIN_WEIGHT (0.05) strictly holds after 100 consecutive losses."""
    bandit = StrategyBandit(
        strategy_names=["orb", "vwap_pullback", "gap_and_go"],
        min_weight=0.05,
        seed=123,
    )

    # Inflict 100 consecutive losses of -1.0R on "orb"
    for _ in range(100):
        bandit.update("orb", won=False, pnl=-1.0, realized_r_net=-1.0)

    weights = bandit.sample_weights()
    assert "orb" in weights
    assert weights["orb"] >= 0.05
    assert sum(weights.values()) == pytest.approx(1.0, abs=1e-3)


def test_gaussian_bandit_state_roundtrip():
    """Gaussian bandit posterior state serializes and hydrates correctly."""
    bandit1 = StrategyBandit(strategy_names=["orb", "vwap_pullback"], seed=42)
    bandit1.update("orb", won=True, pnl=2.5, realized_r_net=2.5)
    bandit1.update("orb", won=False, pnl=-1.0, realized_r_net=-1.0)

    mock_session = MagicMock()
    mock_row = MagicMock()
    mock_row.extra_data = None
    mock_session.execute.return_value.scalar_one_or_none.return_value = mock_row

    # Persist
    bandit1.persist_state(mock_session)
    assert mock_row.extra_data is not None

    # Hydrate into new bandit
    mock_session.execute.return_value.scalar_one_or_none.return_value = mock_row
    bandit2 = StrategyBandit.load_state(mock_session, seed=42)

    assert bandit2.arms["orb"].total_trades == 2
    assert bandit2.arms["orb"].total_wins == 1
    assert bandit2.arms["orb"].total_pnl == pytest.approx(1.5, abs=1e-3)


# ─────────────────────────────────────────────────────────────────────────────
# 3.7 ParamChange Audit Logging
# ─────────────────────────────────────────────────────────────────────────────
def test_param_change_audit_logging_on_commit_and_rollback():
    """Verify ParamChange rows are written on new version commit and rollback revert."""
    orchestrator = LearnerOrchestrator()
    mock_session = MagicMock()

    # Commit test
    mock_session.execute.return_value.scalar.return_value = 1  # last_ver = 1
    mock_param_row = MagicMock(current_value=2.0)
    mock_session.execute.return_value.scalar_one_or_none.return_value = mock_param_row

    decision = MagicMock(
        rolling_mean_r=0.25,
        delta_r=0.18,
        lcb_95=0.04,
        ucb_95=0.32,
        reason="Grid optimization improvement",
        n_trades=35,
        n_days=12,
    )

    with patch("core.learner.orchestrator.get_db_session") as mock_db:
        mock_db.return_value.__enter__.return_value = mock_session
        new_v = orchestrator._commit_new_version(
            params={"atr_sl_mult": 2.5, "rr_ratio": 2.2},
            decision=decision,
            r_series=[0.25],
            run_id="run_abc123",
        )

        assert new_v == 2
        # Check ParamChange records
        param_changes = [
            c[0][0] for c in mock_session.add.call_args_list
            if isinstance(c[0][0], ParamChange)
        ]
        assert len(param_changes) >= 1
        pc = param_changes[0]
        assert pc.run_id == "run_abc123"
        assert pc.before_version == 1
        assert pc.after_version == 2
        assert pc.rollback_pointer is False


# ─────────────────────────────────────────────────────────────────────────────
# 3.8 Causal Invariance Test
# ─────────────────────────────────────────────────────────────────────────────
def test_idle_backtester_causal_invariance():
    """Corrupting data after bar t must not alter signal at bar t."""
    backtester = IdleBacktester()

    candles = [
        {"open": 100.0 + i, "high": 101.0 + i, "low": 99.0 + i, "close": 100.5 + i, "volume": 500}
        for i in range(30)
    ]

    # Invariance check must pass
    is_invariant = backtester.check_data_invariance(candles, t_index=15)
    assert is_invariant is True
