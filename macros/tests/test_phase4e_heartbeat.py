"""
tests/test_phase4e_heartbeat.py — Tests for macros-exec heartbeat and watchdog alerting (Phase 4e).
"""

from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta, timezone
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from exec.position_manager import PositionManager
from exec.watchdog import check_exec_heartbeat, is_market_hours_with_grace, OUTAGE_FLAG_KEY

IST = timezone(timedelta(hours=5, minutes=30))


def test_heartbeat_written_when_no_open_positions():
    """Verify heartbeat is written even when there are 0 open positions (was skipped on old code)."""
    mock_redis = MagicMock()
    mock_alerter = MagicMock()
    pm = PositionManager(redis_client=mock_redis, alerter=mock_alerter)

    # Mock DB query to return 0 positions
    with patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.os.path.exists", return_value=False):
        mock_session = MagicMock()
        mock_session.scalars.return_value.all.return_value = []
        mock_db.return_value.__enter__.return_value = mock_session

        pm.scan_open_positions()

    # Heartbeat must have been updated in Redis
    assert mock_redis.set.called
    calls = [c for c in mock_redis.set.call_args_list if c[0][0] == "macros:heartbeat:exec"]
    assert len(calls) >= 1, "Heartbeat was not written when 0 positions existed!"


def test_heartbeat_written_when_past_cutoff_flat():
    """Verify heartbeat is written when time is past 15:00 cutoff and flat."""
    mock_redis = MagicMock()
    mock_alerter = MagicMock()
    pm = PositionManager(redis_client=mock_redis, alerter=mock_alerter)

    sim_ist = datetime(2026, 11, 24, 15, 5, tzinfo=IST)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return sim_ist

    with patch("exec.position_manager.datetime", FakeDatetime), \
         patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.os.path.exists", return_value=False):
        mock_session = MagicMock()
        mock_session.scalars.return_value.all.return_value = []
        mock_db.return_value.__enter__.return_value = mock_session

        pm.scan_open_positions()

    calls = [c for c in mock_redis.set.call_args_list if c[0][0] == "macros:heartbeat:exec"]
    assert len(calls) >= 1, "Heartbeat was not written when past 15:00 cutoff and flat!"


def test_is_market_hours_with_grace():
    """Market hours with grace: Mon-Fri 09:10-15:35 IST."""
    # Mon 09:09 IST -> False
    dt1 = datetime(2026, 11, 23, 9, 9, tzinfo=IST)
    assert not is_market_hours_with_grace(dt1)

    # Mon 09:10 IST -> True (grace starts)
    dt2 = datetime(2026, 11, 23, 9, 10, tzinfo=IST)
    assert is_market_hours_with_grace(dt2)

    # Mon 15:35 IST -> True (grace ends)
    dt3 = datetime(2026, 11, 23, 15, 35, tzinfo=IST)
    assert is_market_hours_with_grace(dt3)

    # Mon 15:36 IST -> False
    dt4 = datetime(2026, 11, 23, 15, 36, tzinfo=IST)
    assert not is_market_hours_with_grace(dt4)

    # Saturday 11:00 IST -> False (weekend)
    dt5 = datetime(2026, 11, 28, 11, 0, tzinfo=IST)
    assert not is_market_hours_with_grace(dt5)


def test_watchdog_suppresses_alerts_outside_market_hours_when_flat():
    """Watchdog must NOT alert if market is closed and 0 positions exist."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = None  # No heartbeat in Redis!
    mock_alerter = MagicMock()

    # Off-market time: Saturday 20:00 IST
    off_market_time = datetime(2026, 11, 28, 20, 0, tzinfo=IST)

    healthy, msg = check_exec_heartbeat(
        redis_client=mock_redis,
        alerter=mock_alerter,
        open_positions=0,
        current_time=off_market_time,
    )
    assert not healthy  # Heartbeat is failed
    assert not mock_alerter.send_alert.called, "Alert was sent outside market hours with 0 open positions!"


def test_watchdog_alerts_during_market_hours_or_with_open_positions():
    """Watchdog alerts if during market hours OR when open positions exist."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = None
    mock_alerter = MagicMock()

    # Case A: Market hours (Mon 10:30 IST) with 0 open positions -> MUST ALERT
    mkt_time = datetime(2026, 11, 23, 10, 30, tzinfo=IST)
    check_exec_heartbeat(
        redis_client=mock_redis,
        alerter=mock_alerter,
        open_positions=0,
        current_time=mkt_time,
    )
    assert mock_alerter.send_alert.called
    mock_alerter.reset_mock()

    # Case B: Off-market hours (Mon 22:00 IST) with 2 open positions -> MUST ALERT
    off_time = datetime(2026, 11, 23, 22, 0, tzinfo=IST)
    check_exec_heartbeat(
        redis_client=mock_redis,
        alerter=mock_alerter,
        open_positions=2,
        current_time=off_time,
    )
    assert mock_alerter.send_alert.called


def test_watchdog_alert_text_positions_unmonitored_only_if_open_positions():
    """Alert text mentions unmonitored positions ONLY if open positions > 0."""
    mkt_time = datetime(2026, 11, 23, 10, 30, tzinfo=IST)

    # 0 open positions
    mock_redis1 = MagicMock()
    mock_redis1.get.return_value = None
    mock_alt1 = MagicMock()
    check_exec_heartbeat(redis_client=mock_redis1, alerter=mock_alt1, open_positions=0, current_time=mkt_time)
    desc1 = mock_alt1.send_alert.call_args[1]["description"]
    assert "open position(s) are UNMONITORED" not in desc1
    assert "No open positions" in desc1

    # 3 open positions
    mock_redis2 = MagicMock()
    mock_redis2.get.return_value = None
    mock_alt2 = MagicMock()
    check_exec_heartbeat(redis_client=mock_redis2, alerter=mock_alt2, open_positions=3, current_time=mkt_time)
    desc2 = mock_alt2.send_alert.call_args[1]["description"]
    assert "3 open position(s) are UNMONITORED" in desc2


def test_watchdog_dedup_and_recovery():
    """Verify at most one outage alert per outage plus a recovered alert upon restoration."""
    storage: dict[str, Any] = {}
    mock_redis = MagicMock()
    mock_redis.get.side_effect = lambda k: storage.get(k)
    mock_redis.set.side_effect = lambda k, v, **kw: storage.update({k: v})
    mock_redis.delete.side_effect = lambda k: storage.pop(k, None)
    mock_alerter = MagicMock()

    mkt_time = datetime(2026, 11, 23, 10, 30, tzinfo=IST)

    # 1. First failure check -> Dispatches alert
    check_exec_heartbeat(redis_client=mock_redis, alerter=mock_alerter, open_positions=1, current_time=mkt_time)
    assert mock_alerter.send_alert.call_count == 1
    assert storage.get(OUTAGE_FLAG_KEY) == "1"

    # 2. Second failure check -> DEDUPED (no second alert)
    check_exec_heartbeat(redis_client=mock_redis, alerter=mock_alerter, open_positions=1, current_time=mkt_time)
    assert mock_alerter.send_alert.call_count == 1, "Duplicate alert was sent during ongoing outage!"

    # 3. Third check: Heartbeat restored!
    import time
    storage["macros:heartbeat:exec"] = str(int(time.time())).encode("utf-8")
    check_exec_heartbeat(redis_client=mock_redis, alerter=mock_alerter, open_positions=1, current_time=mkt_time)
    assert mock_alerter.send_alert.call_count == 2
    recovery_title = mock_alerter.send_alert.call_args[1]["title"]
    assert "RECOVERED" in recovery_title
    assert OUTAGE_FLAG_KEY not in storage
