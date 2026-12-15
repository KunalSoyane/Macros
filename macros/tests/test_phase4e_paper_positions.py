"""
tests/test_phase4e_paper_positions.py — End-to-end tests for paper execution, position monitoring, and per-symbol guard (Phase 4e).
"""

from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta, timezone
import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from core.data.models import Order, Position, Trade
from exec.paper_broker import PaperBroker
from exec.position_manager import PositionManager
from risk_guard.guard import RiskGuard
from risk_guard.signer import build_signed_order

IST = timezone(timedelta(hours=5, minutes=30))


def test_paper_short_sell_creates_open_position():
    """Verify that a SELL order on a flat symbol creates an open SHORT position with SL/TP."""
    broker = PaperBroker(slippage_pct=0.0005)

    order_payload = {
        "order_id": "ord_test_short_001",
        "symbol": "TATASTEEL",
        "side": "SELL",
        "qty": 300,
        "price": 170.0,
        "sl": 175.0,
        "tp": 160.0,
        "product": "MIS",
        "segment": "EQUITY",
        "leverage": 5.0,
        "ts": int(datetime.now(timezone.utc).timestamp()),
    }
    signed_order = build_signed_order(order_payload)

    # Mock DB session
    existing_pos = Position(
        symbol="TATASTEEL",
        product="MIS",
        segment="EQUITY",
        qty=0,
        side="FLAT",
        leverage=5.0,
        avg_entry_price=0.0,
        is_open=False,
    )

    with patch("exec.paper_broker.get_db_session") as mock_db:
        mock_session = MagicMock()
        mock_session.scalars.return_value.first.return_value = existing_pos
        mock_db.return_value.__enter__.return_value = mock_session

        broker.execute_order(signed_order)

        # Invariant: position must now be open, SHORT, and sl_price populated
        assert existing_pos.is_open is True
        assert existing_pos.side == "SHORT"
        assert existing_pos.qty == 300
        assert existing_pos.avg_entry_price > 0
        assert existing_pos.sl_price is not None
        assert existing_pos.tp_price is not None


def test_per_symbol_guard_blocks_duplicate_entry_with_open_position():
    """RiskGuard must reject a proposal if the symbol already has an open position."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = None
    guard = RiskGuard(redis_client=mock_redis)

    # Proposal for TATASTEEL
    proposal = {
        "proposal_id": "prop_test_001",
        "symbol": "TATASTEEL",
        "strategy": "MeanReversionStrategy",
        "side": "SELL",
        "qty": 300,
        "price": 170.0,
        "sl": 175.0,
        "tp": 160.0,
        "open_symbols": ["TATASTEEL", "RELIANCE"],  # TATASTEEL is already open!
    }

    with patch("risk_guard.guard.settings") as mock_settings:
        mock_settings.ENTRY_CUTOFF_IST = "23:59"
        mock_settings.DAILY_LOSS_LIMIT_INR = 1000.0
        mock_settings.EQUITY_FLOOR_INR = 8000.0
        mock_settings.MAX_OPEN_POSITIONS = 3
        mock_settings.MAX_TRADES_PER_DAY = 6
        decision, signed_order = guard.process_proposal(
            proposal=proposal,
            current_equity=10000.0,
            current_daily_pnl=0.0,
            current_open_positions=1,
            available_cash=8000.0,
        )

    assert decision.verdict == "REJECTED"
    assert signed_order is None
    assert "already has an active open position" in decision.reason


def test_per_symbol_guard_blocks_duplicate_entry_with_pending_order():
    """RiskGuard must reject a proposal if the symbol has a pending order in DB."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = None
    guard = RiskGuard(redis_client=mock_redis)

    proposal = {
        "proposal_id": "prop_test_002",
        "symbol": "TATASTEEL",
        "strategy": "DonchianBreakoutStrategy",
        "side": "BUY",
        "qty": 300,
        "price": 170.0,
        "sl": 165.0,
        "tp": 180.0,
        # open_symbols omitted to test DB fallback query
    }

    with patch("core.data.db.get_db_session") as mock_db, patch("risk_guard.guard.settings") as mock_settings:
        mock_settings.ENTRY_CUTOFF_IST = "23:59"
        mock_settings.DAILY_LOSS_LIMIT_INR = 1000.0
        mock_settings.EQUITY_FLOOR_INR = 8000.0
        mock_settings.MAX_OPEN_POSITIONS = 3
        mock_settings.MAX_TRADES_PER_DAY = 6
        mock_session = MagicMock()
        # No open position
        mock_session.query.return_value.filter.return_value.first.side_effect = [
            None,  # Position.is_open is None
            MagicMock(id=1, symbol="TATASTEEL", status="PENDING"),  # Order.status == PENDING
        ]
        mock_db.return_value.__enter__.return_value = mock_session

        decision, signed_order = guard.process_proposal(
            proposal=proposal,
            current_equity=10000.0,
            current_daily_pnl=0.0,
            current_open_positions=0,
            available_cash=10000.0,
        )

        assert decision.verdict == "REJECTED"
        assert signed_order is None
        assert "already has an active open position or pending order" in decision.reason


def test_end_to_end_paper_fill_to_exec_sl_exit():
    """End-to-end: Paper fill -> open Position row with SL -> PositionManager sees it -> SL breach exits."""
    # 1. Paper Broker executes order
    broker = PaperBroker(slippage_pct=0.0005)
    order_payload = {
        "order_id": "ord_e2e_001",
        "symbol": "RELIANCE",
        "side": "BUY",
        "qty": 10,
        "price": 2500.0,
        "sl": 2450.0,
        "tp": 2600.0,
        "product": "MIS",
        "segment": "EQUITY",
        "leverage": 5.0,
        "ts": int(datetime.now(timezone.utc).timestamp()),
    }
    signed_order = build_signed_order(order_payload)

    pos = Position(
        id=999,
        symbol="RELIANCE",
        product="MIS",
        segment="EQUITY",
        qty=0,
        side="FLAT",
        leverage=5.0,
        avg_entry_price=0.0,
        is_open=False,
    )

    with patch("exec.paper_broker.get_db_session") as mock_db:
        mock_session = MagicMock()
        mock_session.scalars.return_value.first.return_value = pos
        mock_db.return_value.__enter__.return_value = mock_session

        broker.execute_order(signed_order)

    assert pos.is_open is True
    assert pos.side == "LONG"
    assert pos.sl_price < 2500.0

    # 2. PositionManager monitors it and detects SL breach
    mock_redis = MagicMock()
    mock_alerter = MagicMock()
    pm = PositionManager(redis_client=mock_redis, alerter=mock_alerter)

    # Market open at 10:30 IST weekday (match opened_at to sim_time)
    sim_time = datetime(2026, 11, 23, 10, 30, tzinfo=IST)
    pos.opened_at = sim_time

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return sim_time

    # Simulate market data where low_price breaches SL (2440.0 <= 2450.0)
    with patch("exec.position_manager.datetime", FakeDatetime), \
         patch("exec.position_manager.get_db_session") as mock_pm_db, \
         patch.object(pm, "get_market_data", return_value=(2445.0, 2510.0, 2440.0, sim_time.timestamp(), False)), \
         patch.object(pm, "execute_with_retry", return_value=(True, "SL filled", 2445.0)) as mock_exec_retry:

        pm_session = MagicMock()
        pm_session.scalars.return_value.all.return_value = [pos]
        mock_pm_db.return_value.__enter__.return_value = pm_session

        pm.scan_open_positions()

        # execute_with_retry must be called to close the position
        assert mock_exec_retry.called
        call_kwargs = mock_exec_retry.call_args[1]
        assert call_kwargs["symbol"] == "RELIANCE"
        assert call_kwargs["side"] == "SELL"
        assert call_kwargs["reason"] == "🛑 STOP LOSS HIT"
