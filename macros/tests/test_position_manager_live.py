"""
tests/test_position_manager_live.py — Unit tests for live exit execution in PositionManager (Sniper).
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch
import pytest

from exec.position_manager import PositionManager


def test_paper_mode_exit_does_not_call_live_broker():
    """In paper mode, PositionManager does not invoke live exit order API."""
    mock_broker = MagicMock()
    mock_alerter = MagicMock()
    mock_redis = MagicMock()

    manager = PositionManager(redis_client=mock_redis, alerter=mock_alerter, broker=mock_broker)

    fake_pos = MagicMock()
    fake_pos.id = 1
    fake_pos.is_open = True
    fake_pos.side = "LONG"
    fake_pos.avg_entry_price = 100.0
    fake_pos.realized_pnl = 0.0

    mock_session = MagicMock()
    mock_session.scalars.return_value.first.return_value = fake_pos

    with patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.settings") as mock_settings:
        mock_settings.MACROS_ENV = "paper"
        mock_db.return_value.__enter__.return_value = mock_session

        ok, msg, exit_price = manager.execute_with_retry(
            position_id=1,
            symbol="SAIL",
            side="LONG",
            quantity=10,
            exit_price=105.0,
            reason="TAKE_PROFIT",
        )

        assert ok is True
        mock_broker.place_exit_order.assert_not_called()
        assert fake_pos.is_open is False
        assert fake_pos.side == "FLAT"


def test_live_mode_calls_broker_exit_order():
    """In live mode, PositionManager calls place_exit_order on the broker."""
    mock_broker = MagicMock()
    mock_broker.place_exit_order.return_value = (True, "Success", 104.95)
    mock_alerter = MagicMock()
    mock_redis = MagicMock()

    manager = PositionManager(redis_client=mock_redis, alerter=mock_alerter, broker=mock_broker)

    fake_pos = MagicMock()
    fake_pos.id = 2
    fake_pos.is_open = True
    fake_pos.side = "LONG"
    fake_pos.avg_entry_price = 100.0
    fake_pos.realized_pnl = 0.0

    mock_session = MagicMock()
    mock_session.scalars.return_value.first.return_value = fake_pos

    with patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.settings") as mock_settings:
        mock_settings.MACROS_ENV = "live"
        mock_db.return_value.__enter__.return_value = mock_session

        ok, msg, exit_price = manager.execute_with_retry(
            position_id=2,
            symbol="SAIL",
            side="LONG",
            quantity=10,
            exit_price=105.0,
            reason="TAKE_PROFIT",
        )

        assert ok is True
        assert exit_price == 104.95
        mock_broker.place_exit_order.assert_called_once_with(
            position_id=2,
            symbol="SAIL",
            side="LONG",
            quantity=10,
            exit_price=105.0,
            reason="TAKE_PROFIT",
            product="MIS",
            segment="EQUITY",
        )
        assert fake_pos.is_open is False
        assert fake_pos.side == "FLAT"


def test_live_mode_exit_failure_retries_and_alerts():
    """If live exit fails across all retries, PositionManager returns False and alerts Discord."""
    mock_broker = MagicMock()
    mock_broker.place_exit_order.return_value = (False, "Order rejected by exchange", 100.0)
    mock_alerter = MagicMock()
    mock_redis = MagicMock()

    manager = PositionManager(redis_client=mock_redis, alerter=mock_alerter, broker=mock_broker)

    fake_pos = MagicMock()
    fake_pos.id = 3
    fake_pos.is_open = True
    fake_pos.side = "LONG"
    fake_pos.avg_entry_price = 100.0

    mock_session = MagicMock()
    mock_session.scalars.return_value.first.return_value = fake_pos

    with patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.settings") as mock_settings, \
         patch("time.sleep"):
        mock_settings.MACROS_ENV = "live"
        mock_db.return_value.__enter__.return_value = mock_session

        ok, msg, _ = manager.execute_with_retry(
            position_id=3,
            symbol="SAIL",
            side="LONG",
            quantity=10,
            exit_price=95.0,
            reason="STOP_LOSS",
            max_retries=2,
        )

        assert ok is False
        assert "Live exit order failed" in msg
        assert mock_broker.place_exit_order.call_count == 2
        mock_alerter.send_alert.assert_called_once()
        # Position must NOT be marked closed if broker exit failed
        assert fake_pos.is_open is True

