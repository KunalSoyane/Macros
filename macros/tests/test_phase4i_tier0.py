"""
tests/test_phase4i_tier0.py — Phase 4i Tier 0 tests:
Item 3: Redis outage drill — exec keeps monitoring open positions from Postgres;
        core and risk-guard fail closed on new entries.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import redis

from exec.position_manager import PositionManager
from risk_guard.guard import RiskGuard

IST = timezone(timedelta(hours=5, minutes=30))


def test_redis_outage_exec_continues_monitoring_from_postgres():
    """When Redis is down, PositionManager must still read open positions from Postgres and monitor SL/TP."""
    import exec.position_manager as pm_mod
    mock_redis = MagicMock()
    mock_redis.set.side_effect = redis.exceptions.ConnectionError("Error -2 connecting to redis:6379")
    mock_redis.get.side_effect = redis.exceptions.ConnectionError("Error -2 connecting to redis:6379")

    pm = PositionManager(redis_client=mock_redis, alerter=MagicMock())

    sim_now = datetime(2026, 11, 26, 11, 0, tzinfo=IST)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return sim_now

    fake_pos = SimpleNamespace(
        id=99,
        symbol="RELIANCE",
        product="MIS",
        segment="EQUITY",
        side="LONG",
        qty=1,
        avg_entry_price=1300.0,
        current_price=1300.0,
        sl_price=1280.0,
        tp_price=1340.0,
        leverage=1.0,
        liquidation_price=None,
        margin_used=0.0,
        opened_at=sim_now,
        updated_at=sim_now,
    )

    with patch("exec.position_manager.datetime", FakeDatetime), \
         patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.os.path.exists", return_value=False), \
         patch.object(pm_mod.log, "warning", wraps=pm_mod.log.warning) as mock_warn, \
         patch.object(pm, "get_market_data", return_value=(1275.0, 1278.0, 1274.0, sim_now.timestamp(), False)), \
         patch.object(pm, "execute_with_retry", return_value=(True, "ok", 1275.0)) as mock_exit:
        mock_session = MagicMock()
        mock_session.scalars.return_value.all.return_value = [fake_pos]
        mock_db.return_value.__enter__.return_value = mock_session

        pm.scan_open_positions()

    assert mock_exit.call_count == 1
    assert "STOP LOSS" in mock_exit.call_args.kwargs["reason"]
    assert any("continuing SL/TP position monitoring from Postgres" in str(c) for c in mock_warn.call_args_list)


def test_redis_outage_risk_guard_fails_closed():
    """When Redis is down, RiskGuard.evaluate_proposal must fail closed (raise ConnectionError, never approve)."""
    mock_redis = MagicMock()
    mock_redis.get.side_effect = redis.exceptions.ConnectionError("redis down")
    guard = RiskGuard(redis_client=mock_redis)

    prop = {
        "proposal_id": "p1",
        "symbol": "RELIANCE",
        "strategy": "momentum",
        "side": "BUY",
        "qty": 1,
        "price": 1300.0,
        "sl": 1280.0,
        "tp": 1340.0,
        "product": "MIS",
        "segment": "EQUITY",
    }
    from config import settings
    safe_equity = max(25000.0, float(settings.EQUITY_FLOOR_INR) + 5000.0)
    with pytest.raises(redis.exceptions.ConnectionError):
        guard.process_proposal(
            proposal=prop,
            current_equity=safe_equity,
            current_daily_pnl=0.0,
            current_open_positions=0,
            available_cash=safe_equity,
        )


def test_redis_outage_core_aborts_cycle_fail_closed():
    """When Redis is down, TradingEngine.run_cycle must abort fast and fail closed (0 proposals)."""
    from core.engine import TradingEngine

    engine = TradingEngine.__new__(TradingEngine)
    mock_redis = MagicMock()
    mock_redis.ping.side_effect = redis.exceptions.ConnectionError("Error -2 connecting to redis:6379")
    engine.r = mock_redis
    engine.redis_failure_count = 0
    engine.alerter = MagicMock()
    engine.cycle_count = 0

    sim_now = datetime(2026, 12, 1, 11, 0, tzinfo=IST)

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return sim_now if tz else sim_now.replace(tzinfo=None)

    with patch("core.engine.datetime", FakeDatetime):
        result = engine.run_cycle()
    assert result["status"] == "FAILED"
    assert "Redis pre-flight failed" in result["reason"]
    assert result["proposals_generated"] == 0
    assert engine.redis_failure_count == 1
