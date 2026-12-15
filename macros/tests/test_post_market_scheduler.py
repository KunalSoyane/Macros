"""Unit tests for PostMarketScheduler in core.learner.scheduler."""

from datetime import datetime
from unittest.mock import AsyncMock, patch
import pytest

from core.learner.scheduler import IST, PostMarketScheduler, is_market_open


@pytest.mark.anyio
async def test_scheduler_secs_until_next_trigger():
    mock_orchestrator = AsyncMock()
    scheduler = PostMarketScheduler(mock_orchestrator)

    secs = scheduler._secs_until_next_trigger()
    assert secs > 0.0
    # Less than 24 hours + 60 seconds
    assert secs <= 86460.0


def test_is_market_open_logic():
    # Monday 11:00 AM IST (Market Open)
    mon_morning = datetime(2026, 10, 26, 11, 0, 0, tzinfo=IST)
    assert is_market_open(mon_morning) is True

    # Monday 7:00 PM IST (19:00 - Market Closed)
    mon_evening = datetime(2026, 10, 26, 19, 0, 0, tzinfo=IST)
    assert is_market_open(mon_evening) is False

    # Monday 08:30 AM IST (Pre-market - Market Closed)
    mon_early = datetime(2026, 10, 26, 8, 30, 0, tzinfo=IST)
    assert is_market_open(mon_early) is False

    # Saturday 11:00 AM IST (Weekend - Market Closed)
    sat_morning = datetime(2026, 10, 31, 11, 0, 0, tzinfo=IST)
    assert is_market_open(sat_morning) is False


@pytest.mark.anyio
async def test_scheduler_run_and_stop_off_market():
    mock_orchestrator = AsyncMock()
    mock_orchestrator.run_once.return_value = {"status": "APPLIED"}
    mock_orchestrator.run_idle_backtest_sweep.return_value = {
        "best_params": {"sl_multiplier": 1.2, "tp_multiplier": 2.5},
        "best_mean_r": 0.25,
        "p5_r": 0.1,
        "p95_r": 0.4,
    }

    scheduler = PostMarketScheduler(mock_orchestrator)

    sleep_count = 0
    # Fixed post-market time: Tuesday 2026-11-24 16:00 IST (past 15:45 run_time, not market hours)
    # This makes the test time-independent: the scheduler proceeds past the guard on first iteration.
    fixed_now = datetime(2026, 11, 24, 16, 0, 0, tzinfo=IST)

    with patch("core.learner.scheduler.is_market_open", return_value=False), patch(
        "core.learner.scheduler.datetime"
    ) as mock_dt, patch(
        "core.learner.scheduler.asyncio.sleep", new_callable=AsyncMock
    ) as mock_sleep, patch.object(
        scheduler, "_verify_session_complete", new_callable=AsyncMock, return_value=True
    ):
        mock_dt.now.return_value = fixed_now

        def side_effect(_duration):
            nonlocal sleep_count
            sleep_count += 1
            if sleep_count >= 1:
                scheduler.stop()

        mock_sleep.side_effect = side_effect
        await scheduler.run()

    assert mock_orchestrator.run_once.called, "run_once must be called in off-market post-run-time"
    assert mock_orchestrator.run_idle_backtest_sweep.called, "idle sweep must be called after run_once"
