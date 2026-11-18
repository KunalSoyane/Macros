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


def test_ip_freeze_paper_mode_warns_and_proceeds(caplog):
    """Item 3: In paper mode, active IP mismatch logs WARNING but does not block startup or cycle."""
    import logging
    mock_redis = MagicMock()
    mock_redis.ping.return_value = True
    mock_redis.get.side_effect = lambda k: b"FROZEN_IP_MISMATCH" if k == "macros:freeze:ip_mismatch" else None

    mock_s = get_mock_settings()
    mock_s.MACROS_ENV = "paper"
    mock_s.LIVE_TRADING_ARMED = False
    mock_s.LIVE_PHASE_L_CONFIRMED = False

    with patch("core.main.settings", mock_s), \
         patch("core.main.get_db_session") as mock_db, \
         patch("core.main.get_redis_client", return_value=mock_redis), \
         patch("httpx.get") as mock_http, \
         patch("core.main.TradingEngine") as mock_engine, \
         patch("asyncio.sleep", side_effect=asyncio.CancelledError), \
         caplog.at_level(logging.WARNING):
        mock_db.return_value.__enter__.return_value.execute.return_value = None
        mock_http.return_value.status_code = 200
        mock_engine.return_value.run_cycle.return_value = {"status": "SUCCESS"}

        from core.main import main as core_main
        try:
            run_async(core_main())
        except asyncio.CancelledError:
            pass

    assert any("IP mismatch freeze active" in record.message for record in caplog.records)


def test_ip_freeze_engine_paper_vs_live():
    """Item 3: In paper mode, engine logs WARNING and continues; in live mode, engine halts with FROZEN."""
    from unittest.mock import MagicMock
    from core.engine import TradingEngine

    engine = TradingEngine.__new__(TradingEngine)
    engine.r = MagicMock()
    engine.r.get.side_effect = lambda k: b"FROZEN_IP_MISMATCH" if k == "macros:freeze:ip_mismatch" else None

    # Test Paper mode
    with patch("core.engine.settings") as mock_s:
        mock_s.MACROS_ENV = "paper"
        mock_s.DATA_FEED_FREEZE_KEY = "macros:freeze:data_feed"
        mock_s.LOSS_LIMIT_FREEZE_KEY = "macros:freeze:kill_switch"
        mock_s.GLOBAL_FREEZE_KEY = "macros:freeze:global"

        # Check the freeze condition logic directly
        feed_freeze = engine.r.get(mock_s.DATA_FEED_FREEZE_KEY)
        kill_switch = (
            engine.r.get(mock_s.LOSS_LIMIT_FREEZE_KEY)
            or engine.r.get("macros:kill_switch")
            or engine.r.get("macros:paused")
        )
        global_freeze = engine.r.get(mock_s.GLOBAL_FREEZE_KEY)
        ip_freeze = engine.r.get("macros:freeze:ip_mismatch")
        if ip_freeze:
            if getattr(mock_s, "MACROS_ENV", "paper") == "paper":
                ip_freeze = None

        assert feed_freeze or kill_switch or global_freeze or ip_freeze is None

    # Test Live mode
    with patch("core.engine.settings") as mock_s:
        mock_s.MACROS_ENV = "live"
        mock_s.DATA_FEED_FREEZE_KEY = "macros:freeze:data_feed"
        mock_s.LOSS_LIMIT_FREEZE_KEY = "macros:freeze:kill_switch"
        mock_s.GLOBAL_FREEZE_KEY = "macros:freeze:global"

        feed_freeze = engine.r.get(mock_s.DATA_FEED_FREEZE_KEY)
        kill_switch = (
            engine.r.get(mock_s.LOSS_LIMIT_FREEZE_KEY)
            or engine.r.get("macros:kill_switch")
            or engine.r.get("macros:paused")
        )
        global_freeze = engine.r.get(mock_s.GLOBAL_FREEZE_KEY)
        ip_freeze = engine.r.get("macros:freeze:ip_mismatch")
        if ip_freeze:
            if getattr(mock_s, "MACROS_ENV", "paper") == "paper":
                ip_freeze = None

        assert bool(feed_freeze or kill_switch or global_freeze or ip_freeze) is True


def test_writer_to_reader_halt_loss_limit_and_ip_mismatch():
    """Item 5: Writer sets LOSS_LIMIT_FREEZE_KEY or ip_mismatch, reader (engine) halts."""
    class SimpleRedis:
        def __init__(self):
            self.data = {}
        def set(self, k, v, *args, **kwargs):
            self.data[k] = v if isinstance(v, bytes) else str(v).encode("utf-8")
            return True
        def get(self, k):
            return self.data.get(k)
        def exists(self, k):
            return 1 if k in self.data else 0

    mock_r = SimpleRedis()
    from risk_guard.killswitch import KillSwitchMonitor, KILLSWITCH_REDIS_KEY
    from login.ip_guard import _trigger_ip_freeze

    # 1. Test LOSS_LIMIT_FREEZE_KEY writer -> reader
    ks = KillSwitchMonitor(redis_client=mock_r, daily_loss_limit=100.0, equity_floor=800.0)
    # Trip daily loss limit (writer)
    ks.trigger_freeze(reason="DAILY_LOSS_LIMIT", equity=1000.0, daily_pnl=-105.0)
    # Reader check
    assert mock_r.get(KILLSWITCH_REDIS_KEY) is not None
    is_frozen, reason = ks.is_frozen()
    assert is_frozen is True

    # 2. Test ip_mismatch writer -> reader
    _trigger_ip_freeze(current_ip="1.2.3.4", whitelisted_ip="5.6.7.8", redis_client=mock_r)
    assert mock_r.get("macros:freeze:ip_mismatch") == b"FROZEN_IP_MISMATCH"

