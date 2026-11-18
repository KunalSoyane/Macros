"""
macros/tests/test_startup_refusal.py — Tests for Item 10 Startup Refusal Gate.

When LIVE_TRADING_ARMED=True:
(a) IP mismatch active -> refuses to start with sys.exit(1)
(b) Kill-switch key set -> refuses to start with sys.exit(1)
(c) Redis down -> refuses to start with sys.exit(1)
(d) DB down -> refuses to start with sys.exit(1)
(e) All OK -> starts without exiting
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock, patch
import pytest


def get_mock_settings():
    s = MagicMock()
    s.MACROS_ENV = "live"
    s.LIVE_TRADING_ARMED = True
    s.LIVE_PHASE_L_CONFIRMED = True
    s.RISK_GUARD_URL = "http://risk-guard:8000"
    s.LOSS_LIMIT_FREEZE_KEY = "macros:freeze:kill_switch"
    s.GLOBAL_FREEZE_KEY = "macros:freeze:global"
    s.DATA_FEED_FREEZE_KEY = "macros:freeze:data_feed"
    s.CYCLE_SECONDS = 300.0
    return s


def run_async(coro):
    return asyncio.run(coro)


def test_startup_refusal_ip_mismatch():
    """LIVE_TRADING_ARMED=True with active IP mismatch must refuse startup (exit 1)."""
    mock_redis = MagicMock()
    mock_redis.ping.return_value = True
    mock_redis.get.side_effect = lambda k: b"ip_drift_detected" if k == "macros:freeze:ip_mismatch" else None

    mock_s = get_mock_settings()
    with patch("core.main.settings", mock_s), \
         patch("core.main.get_db_session") as mock_db, \
         patch("core.main.get_redis_client", return_value=mock_redis), \
         patch("httpx.get") as mock_http:
        mock_db.return_value.__enter__.return_value.execute.return_value = None
        mock_http.return_value.status_code = 200

        from core.main import main as core_main
        with pytest.raises(SystemExit) as exc_info:
            run_async(core_main())
        assert exc_info.value.code == 1


def test_startup_refusal_kill_switch_active():
    """LIVE_TRADING_ARMED=True with active kill-switch key must refuse startup (exit 1)."""
    mock_redis = MagicMock()
    mock_redis.ping.return_value = True
    mock_redis.get.side_effect = lambda k: b"manual_panic" if k == "macros:kill_switch" else None

    mock_s = get_mock_settings()
    with patch("core.main.settings", mock_s), \
         patch("core.main.get_db_session") as mock_db, \
         patch("core.main.get_redis_client", return_value=mock_redis), \
         patch("httpx.get") as mock_http:
        mock_db.return_value.__enter__.return_value.execute.return_value = None
        mock_http.return_value.status_code = 200

        from core.main import main as core_main
        with pytest.raises(SystemExit) as exc_info:
            run_async(core_main())
        assert exc_info.value.code == 1


def test_startup_refusal_redis_down():
    """LIVE_TRADING_ARMED=True with Redis unreachable must refuse startup (exit 1)."""
    mock_s = get_mock_settings()
    with patch("core.main.settings", mock_s), \
         patch("core.main.get_db_session") as mock_db, \
         patch("core.main.get_redis_client", return_value=None), \
         patch("httpx.get") as mock_http:
        mock_db.return_value.__enter__.return_value.execute.return_value = None
        mock_http.return_value.status_code = 200

        from core.main import main as core_main
        with pytest.raises(SystemExit) as exc_info:
            run_async(core_main())
        assert exc_info.value.code == 1


def test_startup_refusal_db_down():
    """LIVE_TRADING_ARMED=True with DB unreachable must refuse startup (exit 1)."""
    mock_redis = MagicMock()
    mock_redis.ping.return_value = True
    mock_redis.get.return_value = None

    mock_s = get_mock_settings()
    with patch("core.main.settings", mock_s), \
         patch("core.main.get_db_session", side_effect=Exception("DB connection refused")), \
         patch("core.main.get_redis_client", return_value=mock_redis), \
         patch("httpx.get") as mock_http:
        mock_http.return_value.status_code = 200

        from core.main import main as core_main
        with pytest.raises(SystemExit) as exc_info:
            run_async(core_main())
        assert exc_info.value.code == 1


def test_startup_all_ok_proceeds():
    """LIVE_TRADING_ARMED=True with all healthy components must NOT exit with 1."""
    mock_redis = MagicMock()
    mock_redis.ping.return_value = True
    mock_redis.get.return_value = None

    mock_s = get_mock_settings()
    with patch("core.main.settings", mock_s), \
         patch("core.main.get_db_session") as mock_db, \
         patch("core.main.get_redis_client", return_value=mock_redis), \
         patch("httpx.get") as mock_http, \
         patch("core.main.TradingEngine") as mock_engine, \
         patch("asyncio.sleep", side_effect=asyncio.CancelledError):
        mock_db.return_value.__enter__.return_value.execute.return_value = None
        mock_http.return_value.status_code = 200
        mock_engine.return_value.run_cycle.return_value = {"status": "SUCCESS"}

        from core.main import main as core_main
        try:
            run_async(core_main())
        except asyncio.CancelledError:
            pass
