"""
tests/test_learner_service.py — Unit tests for standalone macros-learner service.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from core.learner.main import main as learner_main
from core.learner.health import main as health_main


def test_learner_main_lifecycle():
    """Verify that learner main initializes and starts scheduler."""
    with patch("core.learner.main.LearnerOrchestrator") as mock_orch_cls, \
         patch("core.learner.main.PostMarketScheduler") as mock_sched_cls:
        
        mock_sched = MagicMock()
        async def fake_run():
            await asyncio.sleep(0.01)
            return

        mock_sched.run = AsyncMock(side_effect=fake_run)
        mock_sched.stop = MagicMock()
        mock_sched_cls.return_value = mock_sched

        asyncio.run(learner_main())

        mock_orch_cls.assert_called_once()
        mock_sched_cls.assert_called_once()
        mock_sched.run.assert_awaited_once()


def test_learner_health_check_success():
    """Verify health check exits with code 0 on DB success."""
    with patch("core.data.db.get_db_session") as mock_get_session, \
         patch("login.upstox_login.get_redis_client") as mock_get_redis, \
         patch("sys.exit", side_effect=SystemExit) as mock_exit:
        mock_session = MagicMock()
        mock_get_session.return_value.__enter__.return_value = mock_session
        mock_r = MagicMock()
        mock_r.ping.return_value = True
        mock_get_redis.return_value = mock_r

        with pytest.raises(SystemExit):
            health_main()
        mock_exit.assert_called_once_with(0)


def test_learner_health_check_failure():
    """Verify health check exits with code 1 on DB failure."""
    with patch("core.data.db.get_db_session", side_effect=Exception("DB down")), \
         patch("sys.exit", side_effect=SystemExit) as mock_exit, \
         patch("sys.stderr.write"):
        
        with pytest.raises(SystemExit):
            health_main()
        mock_exit.assert_called_once_with(1)
