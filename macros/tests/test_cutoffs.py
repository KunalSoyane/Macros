"""
macros/tests/test_cutoffs.py — Tests for Step 0.h intraday cutoffs.

Tests:
1. Risk-guard entry cutoff: rejects new entry proposals at or after 15:00 IST (allows exit orders).
2. Engine scan skip: skips symbol scan loop when IST time >= 15:00 IST.
3. Position manager idle cutoff: honors POSITION_IDLE_CUTOFF_IST config (default 15:00 IST)
   instead of hardcoded 14:15.
"""

from __future__ import annotations

import datetime
from datetime import time as dt_time, timezone
from unittest.mock import MagicMock, patch
import zoneinfo
import pytest

from risk_guard.guard import RiskGuard
from core.engine import TradingEngine
from exec.position_manager import PositionManager

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def test_risk_guard_rejects_entry_after_1500_ist():
    """Risk guard rejects entry proposals when time >= 15:00 IST."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = None
    guard = RiskGuard(redis_client=mock_redis)
    proposal = {
        "proposal_id": "prop_test_1505",
        "symbol": "TCS",
        "strategy": "momentum",
        "side": "BUY",
        "qty": 10,
        "price": 2500.0,
        "sl": 2480.0,
        "tp": 2550.0,
        "is_exit": False,
    }

    # At 15:05 IST
    test_now = datetime.datetime(2026, 11, 17, 15, 5, 0, tzinfo=IST)
    with patch("risk_guard.guard.datetime") as mock_dt, \
         patch("risk_guard.guard.get_db_session") as mock_db:
        mock_session = MagicMock()
        mock_db.return_value.__enter__.return_value = mock_session
        mock_dt.now.return_value = test_now

        decision, order = guard.process_proposal(
            proposal,
            current_equity=10000.0,
            current_daily_pnl=0.0,
            current_open_positions=0,
            available_cash=10000.0,
        )

    assert decision.verdict == "REJECTED"
    assert "cutoff" in decision.reason.lower()
    assert order is None


def test_risk_guard_allows_exit_after_1500_ist():
    """Risk guard still allows exit orders when time >= 15:00 IST."""
    guard = RiskGuard(redis_client=MagicMock())
    exit_proposal = {
        "proposal_id": "prop_exit_1505",
        "symbol": "TCS",
        "strategy": "momentum",
        "side": "SELL",
        "qty": 10,
        "price": 2500.0,
        "sl": 0.0,
        "tp": 0.0,
        "is_exit": True,
    }

    test_now = datetime.datetime(2026, 11, 17, 15, 5, 0, tzinfo=IST)
    with patch("risk_guard.guard.datetime") as mock_dt, \
         patch("risk_guard.guard.get_db_session") as mock_db:
        mock_session = MagicMock()
        mock_db.return_value.__enter__.return_value = mock_session
        mock_dt.now.return_value = test_now

        decision, order = guard.process_proposal(
            exit_proposal,
            current_equity=10000.0,
            current_daily_pnl=0.0,
            current_open_positions=0,
            available_cash=10000.0,
        )

    assert decision.verdict == "APPROVED"
    assert order is not None


def test_engine_skips_scan_after_1500_ist():
    """TradingEngine.run_cycle skips scan loop when time >= 15:00 IST."""
    engine = TradingEngine()
    engine._is_market_open = lambda: True

    test_now = datetime.datetime(2026, 11, 17, 15, 2, 0, tzinfo=IST)
    with patch("core.engine.datetime") as mock_dt:
        mock_dt.now.return_value = test_now
        mock_dt.side_effect = lambda *args, **kw: datetime.datetime(*args, **kw)
        summary = engine.run_cycle()

    assert summary.get("status") == "PAST_ENTRY_CUTOFF"
    assert summary.get("proposals_generated") == 0


def test_position_manager_honors_configured_cutoff():
    """Position manager idles at configured POSITION_IDLE_CUTOFF_IST when flat."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = None
    pm = PositionManager(redis_client=mock_redis, broker=MagicMock())

    # Case 1: At 14:30 IST with cutoff 15:00, does NOT idle as past cutoff
    now_1430 = datetime.datetime(2026, 11, 17, 14, 30, 0, tzinfo=IST)
    with patch("exec.position_manager.datetime") as mock_dt, \
         patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.log") as mock_log:

        mock_dt.now.return_value = now_1430
        mock_session = MagicMock()
        mock_session.scalars.return_value.all.return_value = []
        mock_db.return_value.__enter__.return_value = mock_session

        pm.scan_open_positions()
        # Verify it did not log "Past %s, flat"
        logged_msgs = [str(call.args[0]) for call in mock_log.info.call_args_list]
        assert not any("flat. Idling until next session" in msg for msg in logged_msgs)
        assert any("No open positions to monitor" in msg for msg in logged_msgs)

    # Case 2: At 15:05 IST with cutoff 15:00, DOES idle as past cutoff
    now_1505 = datetime.datetime(2026, 11, 17, 15, 5, 0, tzinfo=IST)
    with patch("exec.position_manager.datetime") as mock_dt, \
         patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.log") as mock_log:

        mock_dt.now.return_value = now_1505
        mock_session = MagicMock()
        mock_session.scalars.return_value.all.return_value = []
        mock_db.return_value.__enter__.return_value = mock_session

        pm.scan_open_positions()
        logged_msgs = [str(call.args[0]) for call in mock_log.info.call_args_list]
        assert any("flat. Idling until next session" in msg for msg in logged_msgs)
