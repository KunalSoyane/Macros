"""
macros/tests/test_phase3b_suite.py — Phase 3b Tests:
1. Kill switch limits: loss of 1000 trips it, 999 does not; equity 7999 trips it, 8001 does not.
2. Writer / Reader parity: macros:paused and macros:kill_switch set by writer halt the reader.
3. Intraday square-off: position opened at 14:30 is monitored and squared off at 15:20.
"""

from __future__ import annotations

import datetime
from datetime import time as dt_time, timezone
from unittest.mock import MagicMock, patch
import zoneinfo
import pytest

from config import settings
from risk_guard.killswitch import KillSwitchMonitor, KILLSWITCH_REDIS_KEY
from exec.position_manager import PositionManager

IST = zoneinfo.ZoneInfo("Asia/Kolkata")


def test_kill_switch_loss_limit_thresholds():
    """Verify that a loss of 1000 trips kill switch, while 999 does not."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = None

    monitor = KillSwitchMonitor(redis_client=mock_redis)
    # Default settings.DAILY_LOSS_LIMIT_INR is 1000.0
    assert monitor.daily_loss_limit == 1000.0

    with patch("risk_guard.killswitch.get_db_session") as mock_db:
        mock_db.return_value.__enter__.return_value = MagicMock()

        # 1. Loss of 999 (daily_pnl = -999.0) -> does NOT trip
        is_frozen, reason = monitor.evaluate_state(current_equity=10000.0, current_daily_pnl=-999.0)
        assert is_frozen is False
        assert reason is None

        # 2. Loss of 1000 (daily_pnl = -1000.0) -> TRIPS kill switch
        is_frozen, reason = monitor.evaluate_state(current_equity=10000.0, current_daily_pnl=-1000.0)
        assert is_frozen is True
        assert "Daily loss limit breached" in reason
        mock_redis.set.assert_called_with(KILLSWITCH_REDIS_KEY, reason)


def test_kill_switch_equity_floor_thresholds():
    """Verify that equity 7999 trips kill switch, while 8001 does not."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = None

    monitor = KillSwitchMonitor(redis_client=mock_redis)
    # Default settings.EQUITY_FLOOR_INR is 8000.0
    assert monitor.equity_floor == 8000.0

    with patch("risk_guard.killswitch.get_db_session") as mock_db:
        mock_db.return_value.__enter__.return_value = MagicMock()

        # 1. Equity of 8001 -> does NOT trip
        is_frozen, reason = monitor.evaluate_state(current_equity=8001.0, current_daily_pnl=0.0)
        assert is_frozen is False
        assert reason is None

        # 2. Equity of 7999 -> TRIPS kill switch
        is_frozen, reason = monitor.evaluate_state(current_equity=7999.0, current_daily_pnl=0.0)
        assert is_frozen is True
        assert "Equity floor breached" in reason
        mock_redis.set.assert_called_with(KILLSWITCH_REDIS_KEY, reason)


def test_writer_reader_parity_paused_and_panic():
    """Verify that keys written by dashboard/discord (macros:paused, macros:kill_switch) halt reader."""
    mock_redis = MagicMock()
    monitor = KillSwitchMonitor(redis_client=mock_redis)

    # 1. When macros:paused is set by writer, reader reports frozen
    mock_redis.get.side_effect = lambda k: b"1" if k == "macros:paused" else None
    is_f, _ = monitor.is_frozen()
    assert is_f is True

    # 2. When macros:kill_switch is set by writer, reader reports frozen
    mock_redis.get.side_effect = lambda k: b"1" if k == "macros:kill_switch" else None
    is_f, _ = monitor.is_frozen()
    assert is_f is True

    # 3. When neither is set, reader reports not frozen
    mock_redis.get.side_effect = lambda k: None
    is_f, _ = monitor.is_frozen()
    assert is_f is False


class MockDateTime(datetime.datetime):
    _mock_now = None

    @classmethod
    def now(cls, tz=None):
        if cls._mock_now is not None:
            if tz is not None:
                return cls._mock_now.astimezone(tz) if cls._mock_now.tzinfo else cls._mock_now.replace(tzinfo=tz)
            return cls._mock_now
        return super().now(tz)


def test_position_opened_at_1430_monitored_and_squared_off_at_1520():
    """
    Verify that an intraday MIS position opened at 14:30 IST is monitored without closing,
    and then squared off when scan runs at 15:20 IST.
    """
    mock_redis = MagicMock()
    mock_redis.get.return_value = None
    mock_broker = MagicMock()

    pm = PositionManager(redis_client=mock_redis, broker=mock_broker)
    pm.get_market_data = MagicMock(return_value=(100.0, 100.5, 99.5, 1000.0, False))
    pm.execute_with_retry = MagicMock(return_value=(True, "ORDER_EXECUTED", 100.0))

    # Mock open MIS position opened today
    mock_pos = MagicMock()
    mock_pos.id = 1
    mock_pos.symbol = "RELIANCE"
    mock_pos.product = "MIS"
    mock_pos.segment = "EQUITY"
    mock_pos.side = "LONG"
    mock_pos.qty = 10
    mock_pos.leverage = 1.0
    mock_pos.avg_entry_price = 100.0
    mock_pos.current_price = 100.0
    mock_pos.sl_price = 95.0
    mock_pos.tp_price = 110.0
    mock_pos.liquidation_price = None
    mock_pos.margin_used = 0.0
    mock_pos.is_open = True
    mock_pos.updated_at = datetime.datetime(2026, 11, 18, 14, 30, 0, tzinfo=IST)
    mock_pos.opened_at = datetime.datetime(2026, 11, 18, 14, 30, 0, tzinfo=IST)

    # Case 1: At 14:30 IST -> monitored, SL/TP not hit, execute_with_retry is NOT called
    now_1430 = datetime.datetime(2026, 11, 18, 14, 30, 0, tzinfo=IST)
    MockDateTime._mock_now = now_1430
    with patch("exec.position_manager.datetime", MockDateTime), \
         patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.os.path.exists", return_value=False):
        mock_session = MagicMock()
        mock_session.scalars.return_value.all.return_value = [mock_pos]
        mock_session.get.return_value = mock_pos
        mock_db.return_value.__enter__.return_value = mock_session

        pm.scan_open_positions()
        mock_broker.execute_order.assert_not_called()
        pm.execute_with_retry.assert_not_called()

    # Case 2: At 15:20 IST -> square-off cutoff reached, execute_with_retry IS called with AUTO-SQUARE-OFF
    now_1520 = datetime.datetime(2026, 11, 18, 15, 20, 0, tzinfo=IST)
    MockDateTime._mock_now = now_1520
    with patch("exec.position_manager.datetime", MockDateTime), \
         patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.os.path.exists", return_value=False):
        mock_session = MagicMock()
        mock_session.scalars.return_value.all.return_value = [mock_pos]
        mock_session.get.return_value = mock_pos
        mock_db.return_value.__enter__.return_value = mock_session

        pm.scan_open_positions()
        pm.execute_with_retry.assert_called_once()
        call_kwargs = pm.execute_with_retry.call_args.kwargs
        assert call_kwargs["symbol"] == "RELIANCE"
        assert call_kwargs["side"] == "SELL"
        assert "AUTO-SQUARE-OFF" in call_kwargs["reason"]
