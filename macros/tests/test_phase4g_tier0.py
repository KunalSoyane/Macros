"""tests/test_phase4g_tier0.py — Phase 4g Tier 0 tests (Watchdog Redis resilience, Core fast-abort, Config drift)."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import redis
import yaml

from exec.watchdog import check_exec_heartbeat, reset_redis_outage_state


def test_watchdog_redis_auth_error_alerts_once_and_recovers():
    """Item 3: auth error -> ONE deduped alert, no crash; recovery -> 'recovered' alert."""
    reset_redis_outage_state()
    mock_redis = MagicMock()
    mock_redis.ping.side_effect = redis.exceptions.AuthenticationError("invalid password")
    mock_alerter = MagicMock()

    # First auth error -> sends ONE alert, does not crash
    healthy1, msg1 = check_exec_heartbeat(redis_client=mock_redis, alerter=mock_alerter)
    assert healthy1 is False
    assert "watchdog cannot read Redis" in msg1
    assert mock_alerter.send_alert.call_count == 1
    assert "watchdog cannot read Redis" in mock_alerter.send_alert.call_args.kwargs["title"]

    # Second auth error -> deduped, no second alert
    healthy2, msg2 = check_exec_heartbeat(redis_client=mock_redis, alerter=mock_alerter)
    assert healthy2 is False
    assert mock_alerter.send_alert.call_count == 1

    # Recovery -> sends 'RECOVERED' alert
    mock_redis.ping.side_effect = None
    mock_redis.ping.return_value = True

    def fake_get(key):
        if key == "macros:heartbeat:exec":
            return str(time.time()).encode("utf-8")
        return None

    mock_redis.get.side_effect = fake_get
    healthy3, msg3 = check_exec_heartbeat(redis_client=mock_redis, alerter=mock_alerter)
    assert healthy3 is True
    assert mock_alerter.send_alert.call_count == 2
    assert "RECOVERED" in mock_alerter.send_alert.call_args.kwargs["title"]


def test_core_run_cycle_aborts_fast_on_redis_auth_error(caplog):
    """Item 4: Redis auth error at start of run_cycle aborts fast, logs ERROR, alerts, increments health counter."""
    from core.engine import TradingEngine

    eng = TradingEngine.__new__(TradingEngine)
    eng.r = MagicMock()
    eng.r.ping.side_effect = redis.exceptions.AuthenticationError("WRONGPASS")
    eng.redis_failure_count = 0
    eng.alerter = MagicMock()
    eng.upstox_client = MagicMock()
    eng._is_market_open = MagicMock(return_value=True)

    with caplog.at_level(logging.ERROR, logger="core.engine"):
        with patch("core.engine.settings") as mock_settings:
            mock_settings.MACROS_ENV = "paper"
            mock_settings.ENTRY_CUTOFF_IST = "23:59"
            res = eng.run_cycle()

    assert res["status"] == "FAILED"
    assert "Redis pre-flight failed" in res["reason"]
    assert eng.redis_failure_count == 1
    assert eng.alerter.send_alert.call_count == 1
    assert eng.upstox_client.fetch_intraday_candles.call_count == 0
    assert any(rec.levelno == logging.ERROR and "Redis pre-flight failed" in rec.message for rec in caplog.records)


def test_no_config_drift_across_compose_services():
    """Item 5: All trading/risk/strategy services share .env config and macros-core isolates RISK_SIGNING_KEY."""
    compose_path = Path(__file__).resolve().parent.parent / "docker-compose.yml"
    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    services = data.get("services", {})

    # Services that use env_file: .env directly
    for svc in ["macros-learner", "risk-guard", "macros-exec", "dashboard", "exec-watchdog"]:
        assert svc in services, f"Missing service {svc} in docker-compose.yml"
        env_file = services[svc].get("env_file")
        if isinstance(env_file, list):
            assert ".env" in env_file, f"{svc} must include .env in env_file"
        else:
            assert env_file == ".env", f"{svc} must set env_file: .env to prevent config drift"

    # macros-core must NOT use env_file: .env (RISK_SIGNING_KEY isolation) and must pass shared risk/strategy vars
    core_env = services["macros-core"].get("environment", {})
    assert "env_file" not in services["macros-core"], "macros-core must not mount env_file: .env (RISK_SIGNING_KEY isolation)"
    for key in ["MULTIDAY_ENABLED", "KRONOS_SCORE_INFLUENCE_CAP", "START_CAPITAL_INR", "DAILY_LOSS_LIMIT_INR", "EQUITY_FLOOR_INR"]:
        assert key in core_env, f"macros-core must pass {key} from .env"
