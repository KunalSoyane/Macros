"""Unit tests for LearnerOrchestrator in core.learner.orchestrator."""

import datetime
from unittest.mock import MagicMock, patch
import pytest

from core.data.models import Candle
from core.learner.orchestrator import LearnerOrchestrator


@pytest.mark.anyio
async def test_orchestrator_cooldown_blocks_run():
    orchestrator = LearnerOrchestrator()

    with (
        patch.object(orchestrator, "_in_cooldown", return_value=True),
        patch.object(orchestrator, "_write_run_row"),
        patch("core.learner.orchestrator.get_db_session") as mock_db,
    ):
        mock_sess = MagicMock()
        mock_sess.execute.return_value.scalar.return_value = 10
        mock_sess.execute.return_value.scalar_one_or_none.return_value = None
        mock_db.return_value.__enter__.return_value = mock_sess

        # Pass a known trading weekday (Friday Nov 20 2026) to bypass weekend skip
        from datetime import date as _date
        res = await orchestrator.run_once(trade_date=_date(2026, 11, 20))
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
        mock_sess.execute.return_value.scalar.return_value = 10
        mock_sess.execute.return_value.scalar_one_or_none.return_value = None
        mock_db.return_value.__enter__.return_value = mock_sess

        # Pass a known trading weekday (Friday Nov 20 2026) to bypass weekend skip
        from datetime import date as _date
        res = await orchestrator.run_once(trade_date=_date(2026, 11, 20))
        assert res["status"] in ("UNCHANGED", "APPLIED")
        assert res["rollback_triggered"] is False


@pytest.mark.anyio
async def test_orchestrator_idle_backtest_sweep():
    orchestrator = LearnerOrchestrator()

    mock_candles = [
        Candle(
            instrument_id=1,
            ts=datetime.datetime.now(datetime.timezone.utc),
            open=4500.0 + i,
            high=4510.0 + i,
            low=4490.0 + i,
            close=4505.0 + i,
            volume=1000.0,
            interval="5m",
            source="upstox_hist",
        )
        for i in range(60)
    ]

    with patch("core.learner.orchestrator.get_db_session") as mock_db:
        mock_sess = MagicMock()
        mock_db.return_value.__enter__.return_value = mock_sess
        mock_sess.execute.return_value.scalars.return_value.all.return_value = mock_candles

        res = await orchestrator.run_idle_backtest_sweep()
        assert "best_params" in res
        assert "best_mean_r" in res
        assert res["evaluated_candidates"] > 0
