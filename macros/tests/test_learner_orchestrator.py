"""Unit tests for LearnerOrchestrator in core.learner.orchestrator."""

from unittest.mock import MagicMock, patch
import pytest

from core.learner.orchestrator import LearnerOrchestrator


@pytest.mark.anyio
async def test_orchestrator_cooldown_blocks_run():
    orchestrator = LearnerOrchestrator()

    with patch.object(orchestrator, "_in_cooldown", return_value=True):
        with patch.object(orchestrator, "_write_run_row"):
            res = await orchestrator.run_once()
            assert res["status"] == "SKIPPED"


@pytest.mark.anyio
async def test_orchestrator_normal_cycle_unchanged():
    orchestrator = LearnerOrchestrator()

    with (
        patch.object(orchestrator, "_in_cooldown", return_value=False),
        patch.object(orchestrator, "_load_r_series", return_value=([0.5] * 20, [])),
        patch.object(orchestrator, "_get_active_version", return_value=None),
        patch.object(orchestrator, "_run_shadow_resolver", return_value=[]),
        patch.object(orchestrator, "_commit_new_version", return_value=2),
        patch.object(orchestrator, "_write_run_row"),
        patch("core.learner.orchestrator.get_db_session") as mock_db,
    ):
        mock_sess = MagicMock()
        mock_db.return_value.__enter__.return_value = mock_sess

        res = await orchestrator.run_once()
        assert res["status"] in ("UNCHANGED", "APPLIED")
        assert res["rollback_triggered"] is False


@pytest.mark.anyio
async def test_orchestrator_idle_backtest_sweep():
    orchestrator = LearnerOrchestrator()

    with patch("core.learner.orchestrator.get_db_session") as mock_db:
        mock_sess = MagicMock()
        mock_db.return_value.__enter__.return_value = mock_sess
        # Mock empty candles from DB so it uses generated fallback
        mock_sess.execute.return_value.scalars.return_value.all.return_value = []

        res = await orchestrator.run_idle_backtest_sweep()
        assert "best_params" in res
        assert "best_mean_r" in res
        assert res["evaluated_candidates"] > 0

