"""
tests/test_phase0_safety.py — Comprehensive test suite for Phase 0 Safety Controls.

Verifies:
0.1 Fail-closed live gate & broker factory:
  - With current values (env=live, armed=True, confirmed=False, IP 0.0.0.0):
    no HTTP call to any order endpoint occurs; returns PaperBroker.
  - Paper mode never imports/constructs UpstoxLiveBroker.
  - Mock transport test asserts test fails if any live order URL is reached.
0.3 Config dump allow-list:
  - log_startup_config() never prints any key matching KEY, SECRET, TOKEN, PIN, PASSWORD, TOTP, or URL.
0.4 Startup config sanity report & learner safety refusal:
  - get_startup_config_sanity_report() flags capital, IP, quote age, and bounds.
  - Learner refuses to commit if strategy_weight lower bound allows 0.0 or RR rule is missing.
"""

from __future__ import annotations

import asyncio
from datetime import date
from unittest.mock import MagicMock, patch
from _pytest.outcomes import Failed
import pytest

from config import (
    FORBIDDEN_KEY_SUBSTRINGS,
    get_startup_config_sanity_report,
    log_startup_config,
    settings,
)
from exec.broker_factory import check_live_prerequisites, get_broker
from exec.paper_broker import PaperBroker


class _FrozenPatch:
    """Temporarily override frozen Pydantic settings via object.__setattr__."""

    def __init__(self, obj: object, field: str, value: object) -> None:
        self._obj = obj
        self._field = field
        self._value = value
        self._orig: object = None

    def __enter__(self) -> "_FrozenPatch":
        self._orig = getattr(self._obj, self._field, None)
        object.__setattr__(self._obj, self._field, self._value)
        return self

    def __exit__(self, *_: object) -> None:
        object.__setattr__(self._obj, self._field, self._orig)


# ─────────────────────────────────────────────────────────────────────────────
# Invariant: No live orders in any tests
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def guard_against_live_order_endpoints(monkeypatch):
    """Guard ensuring no test can ever hit live Upstox order endpoints."""
    def forbidden_order_call(self, url, *args, **kwargs):
        url_str = str(url)
        if "order/place" in url_str or "order/cancel" in url_str:
            pytest.fail(f"FATAL: Prohibited live order endpoint reached during test: {url_str}")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"status": "success"}
        mock_resp.text = "success"
        return mock_resp

    monkeypatch.setattr("httpx.Client.post", forbidden_order_call)


# ─────────────────────────────────────────────────────────────────────────────
# 0.1 Fail-Closed Live Gate & Broker Factory Tests
# ─────────────────────────────────────────────────────────────────────────────
def test_broker_factory_current_stack_values_fails_closed():
    """
    With current configuration (MACROS_ENV=live, LIVE_TRADING_ARMED=True,
    LIVE_PHASE_L_CONFIRMED=False, UPSTOX_WHITELISTED_IP=0.0.0.0),
    broker factory MUST return PaperBroker and never hit live order API.
    """
    mock_redis = MagicMock()
    mock_redis.exists.return_value = False
    mock_alerter = MagicMock()

    with _FrozenPatch(settings, "MACROS_ENV", "live"), \
         _FrozenPatch(settings, "LIVE_TRADING_ARMED", True), \
         _FrozenPatch(settings, "LIVE_PHASE_L_CONFIRMED", False), \
         _FrozenPatch(settings, "UPSTOX_WHITELISTED_IP", "0.0.0.0"):

        can_trade_live, reasons = check_live_prerequisites(redis_client=mock_redis)
        assert can_trade_live is False
        assert any("LIVE_PHASE_L_CONFIRMED is False" in r for r in reasons)
        assert any("placeholder" in r for r in reasons)

        broker = get_broker(redis_client=mock_redis, alerter=mock_alerter)
        assert isinstance(broker, PaperBroker)
        mock_alerter.send_alert.assert_called_once()
        assert "LIVE TRADING BLOCKED" in mock_alerter.send_alert.call_args[1]["title"]


def test_broker_factory_paper_mode_never_constructs_live_broker():
    """When MACROS_ENV=paper, broker factory returns PaperBroker without checking live requirements."""
    mock_alerter = MagicMock()

    with _FrozenPatch(settings, "MACROS_ENV", "paper"), \
         _FrozenPatch(settings, "LIVE_TRADING_ARMED", False):

        broker = get_broker(alerter=mock_alerter)
        assert isinstance(broker, PaperBroker)
        mock_alerter.send_alert.assert_not_called()


def test_broker_factory_ip_mismatch_blocks_live():
    """Even if confirmed and armed, an IP mismatch blocks live trading."""
    mock_redis = MagicMock()
    mock_redis.exists.return_value = False
    mock_alerter = MagicMock()

    with _FrozenPatch(settings, "MACROS_ENV", "live"), \
         _FrozenPatch(settings, "LIVE_TRADING_ARMED", True), \
         _FrozenPatch(settings, "LIVE_PHASE_L_CONFIRMED", True), \
         _FrozenPatch(settings, "UPSTOX_WHITELISTED_IP", "49.36.120.15"), \
         patch("exec.broker_factory.get_current_public_ip", return_value="103.21.244.1"), \
         patch("httpx.Client.get") as mock_get:

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_get.return_value = mock_resp

        can_trade_live, reasons = check_live_prerequisites(redis_client=mock_redis)
        assert can_trade_live is False
        assert any("does not match" in r for r in reasons)

        broker = get_broker(redis_client=mock_redis, alerter=mock_alerter)
        assert isinstance(broker, PaperBroker)


def test_broker_factory_mock_transport_fails_on_order_url():
    """Verify that any attempt by a test to call order/place fails the test."""
    with pytest.raises(Failed, match="Prohibited live order endpoint"):
        import httpx
        with httpx.Client() as client:
            client.post("https://api.upstox.com/v2/order/place")


# ─────────────────────────────────────────────────────────────────────────────
# 0.3 Startup Config Dump Allow-List Tests
# ─────────────────────────────────────────────────────────────────────────────
def test_startup_config_dump_contains_no_sensitive_keys():
    """
    log_startup_config() must NEVER contain any key whose name includes
    KEY, SECRET, TOKEN, PIN, PASSWORD, TOTP, or URL.
    """
    dump = log_startup_config()
    assert isinstance(dump, dict)
    assert len(dump) > 0

    for key in dump.keys():
        key_upper = key.upper()
        for forbidden in FORBIDDEN_KEY_SUBSTRINGS:
            assert forbidden not in key_upper, (
                f"Security violation: sensitive key '{key}' found in startup config dump!"
            )


# ─────────────────────────────────────────────────────────────────────────────
# 0.4 Startup Config Sanity Report Tests
# ─────────────────────────────────────────────────────────────────────────────
def test_startup_config_sanity_report_flags_discrepancies():
    """get_startup_config_sanity_report() must flag capital divergences, IP placeholder, etc."""
    with _FrozenPatch(settings, "START_CAPITAL_INR", 10000.0), \
         _FrozenPatch(settings, "DAILY_LOSS_LIMIT_INR", 1000.0), \
         _FrozenPatch(settings, "EQUITY_FLOOR_INR", 8000.0), \
         _FrozenPatch(settings, "UPSTOX_WHITELISTED_IP", "0.0.0.0"), \
         _FrozenPatch(settings, "QUOTE_MAX_AGE_SEC", 600):
        report = get_startup_config_sanity_report()
        flags = report["flags"]

        assert any("START_CAPITAL_INR" in f for f in flags)
        assert any("DAILY_LOSS_LIMIT_INR" in f for f in flags)
        assert any("EQUITY_FLOOR_INR" in f for f in flags)
        assert any("ACTIVE_QUOTE_MAX_AGE_SEC" in f for f in flags)


def test_learner_refuses_commit_on_zero_strategy_weight_or_missing_rr():
    """
    LearnerOrchestrator must refuse to commit parameter changes if
    strategy_weight allows 0.0 or the tp >= 2.0 * sl rule is missing.
    """
    from core.learner.orchestrator import LearnerOrchestrator
    from core.learner.optimizer import GridProposal

    orchestrator = LearnerOrchestrator()

    proposal = GridProposal(
        atr_sl_mult=1.5,
        rr_ratio=2.5,
        estimated_mean_r=0.45,
        is_improvement=True,
    )

    with patch.object(orchestrator, "grid_optimizer") as mock_grid, \
         patch.object(orchestrator, "_commit_new_version") as mock_commit, \
         _FrozenPatch(settings, "PARAM_BOUNDS", {"strategy_weight": (0.0, 1.0)}), \
         _FrozenPatch(settings, "PARAM_CONSTRAINTS", {"sizing_positive": "sizing_multiplier > 0"}):

        mock_grid.select_best_pair.return_value = proposal

        with patch.object(orchestrator, "_in_cooldown", return_value=False), \
             patch.object(orchestrator, "_load_r_series", return_value=([], [])), \
             patch.object(orchestrator, "_run_shadow_resolver", return_value=[]), \
             patch.object(orchestrator, "_write_run_row"), \
             patch("core.learner.orchestrator.get_db_session") as mock_db:

            mock_sess = MagicMock()
            mock_sess.execute.return_value.scalar_one_or_none.return_value = None
            mock_sess.execute.return_value.scalar.return_value = 10  # Stored session data exists
            mock_db.return_value.__enter__.return_value = mock_sess

            # Use an active weekday for trade_date
            coro = orchestrator.run_once(trade_date=date(2026, 11, 2))
            try:
                coro.send(None)
            except StopIteration as e:
                res = e.value

            mock_commit.assert_not_called()
            assert res.get("status") == "UNCHANGED"


def test_discord_alerter_supports_description_and_message_keyword():
    """
    DiscordAlerter.send_alert() must accept either description or message keyword
    without raising TypeError, producing consistent embed payloads.
    """
    from core.alerts.discord import DiscordAlerter

    alerter = DiscordAlerter(webhook_url="https://discord.com/api/webhooks/test/dummy")

    with patch("httpx.Client.post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.status_code = 204
        mock_resp.raise_for_status.return_value = None
        mock_post.return_value = mock_resp

        # Call with description
        success1 = alerter.send_alert(title="Title 1", description="Body from description")
        assert success1 is True
        payload1 = mock_post.call_args[1]["json"]
        assert payload1["embeds"][0]["description"] == "Body from description"

        # Call with message keyword
        success2 = alerter.send_alert(title="Title 2", message="Body from message")
        assert success2 is True
        payload2 = mock_post.call_args[1]["json"]
        assert payload2["embeds"][0]["description"] == "Body from message"

        # Call with both (description takes precedence)
        success3 = alerter.send_alert(title="Title 3", description="Preferred", message="Ignored")
        assert success3 is True
        payload3 = mock_post.call_args[1]["json"]
        assert payload3["embeds"][0]["description"] == "Preferred"

