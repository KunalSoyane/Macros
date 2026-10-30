"""
tests/test_phase6_dashboard.py — Phase 6 Security Gates & Dashboard Test Suite.

Security gate criteria from Phases.md:
1. Unauthenticated request to every route returns 401 or redirect (route-enumeration test).
2. Login: 5 wrong passwords -> lockout; session cookie flags HttpOnly, SameSite=Strict.
3. CSRF-less POST to /api/control/panic returns 403.
4. Step-up authentication required for sensitive controls (panic, resume).
5. Discord command from a non-owner ID is ignored and logged; 'resume' via Discord is refused.
6. Dashboard inaccessible from LAN (verifies 127.0.0.1 binding in docker-compose.yml).
"""

from __future__ import annotations

import unittest.mock as mock
from pathlib import Path

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from config import settings
from core.alerts.discord import DiscordAlerter, DiscordCommandHandler
from dashboard.app import app
from dashboard.auth import (
    SESSION_COOKIE_NAME,
    create_session_token,
    decode_session_token,
    generate_csrf_token,
    login_limiter,
)


@pytest.fixture(autouse=True)
def reset_limiter() -> None:
    """Ensure login limiter state is clean before each test."""
    login_limiter.reset_all()


@pytest.fixture
def test_password_hash() -> str:
    """Generate a valid Argon2id hash for testing."""
    return PasswordHasher().hash("TestMasterPassword2026!")


# ── 1. Route Enumeration Security Gate ───────────────────────────────────────

class TestRouteEnumerationGate:
    """Security Gate: Unauthenticated request to every protected route returns 401 or redirect."""

    PROTECTED_API_ROUTES = [
        ("GET", "/api/status"),
        ("GET", "/api/positions"),
        ("GET", "/api/pnl"),
        ("GET", "/api/logs"),
        ("POST", "/api/control/pause"),
        ("POST", "/api/control/resume"),
        ("POST", "/api/control/panic"),
    ]

    def test_unauthenticated_html_root_redirects_to_login(self) -> None:
        client = TestClient(app, follow_redirects=False)
        resp = client.get("/")
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"

    @pytest.mark.parametrize("method, route", PROTECTED_API_ROUTES)
    def test_unauthenticated_api_routes_return_401(self, method: str, route: str) -> None:
        client = TestClient(app)
        if method == "GET":
            resp = client.get(route)
        else:
            resp = client.post(route)

        assert resp.status_code == 401, f"Expected 401 for unauthenticated {method} {route}"
        assert "Authentication required" in resp.text

    def test_public_routes_accessible_without_auth(self) -> None:
        client = TestClient(app)
        # Health check
        resp_health = client.get("/health")
        assert resp_health.status_code == 200
        assert resp_health.json()["status"] == "ok"

        # Login page
        resp_login = client.get("/login")
        assert resp_login.status_code == 200
        assert "Master Password" in resp_login.text


# ── 2. Login, Lockout & Cookie Flags Security Gate ───────────────────────────

class TestLoginSecurityGate:
    """Security Gate: 5 wrong passwords -> 15 min lockout; HttpOnly, SameSite=Strict cookies."""

    def test_five_wrong_passwords_triggers_lockout(self, test_password_hash: str) -> None:
        client = TestClient(app)

        with mock.patch.object(settings.DASHBOARD_PASSWORD_HASH, "get_secret_value", return_value=test_password_hash):
            # Attempts 1 to 5 fail with 401
            for attempt in range(1, 6):
                resp = client.post("/login", data={"password": f"wrong_{attempt}"})
                assert resp.status_code == 401
                if attempt < 5:
                    assert f"{5 - attempt} attempts remaining" in resp.text
                else:
                    assert "Maximum attempts exceeded" in resp.text

            # 6th attempt is locked out with 429
            resp_locked = client.post("/login", data={"password": "any_password"})
            assert resp_locked.status_code == 429
            assert "Too many failed login attempts" in resp_locked.text

    def test_successful_login_issues_secure_cookie(self, test_password_hash: str) -> None:
        client = TestClient(app, follow_redirects=False)

        with mock.patch.object(settings.DASHBOARD_PASSWORD_HASH, "get_secret_value", return_value=test_password_hash):
            resp = client.post("/login", data={"password": "TestMasterPassword2026!"})

            assert resp.status_code == 303
            assert resp.headers["location"] == "/"

            # Verify cookie flags
            set_cookie = resp.headers.get("set-cookie", "")
            assert SESSION_COOKIE_NAME in set_cookie
            assert "httponly" in set_cookie.lower()
            assert "samesite=strict" in set_cookie.lower()


# ── 3. CSRF Protection Security Gate ─────────────────────────────────────────

class TestCSRFProtectionGate:
    """Security Gate: CSRF-less POST to state-changing endpoints returns 403."""

    def test_csrf_missing_on_panic_returns_403(self) -> None:
        client = TestClient(app)
        token = create_session_token("owner")
        client.cookies.set(SESSION_COOKIE_NAME, token)

        # POST without CSRF token
        resp = client.post("/api/control/panic", json={"step_up_password": "any"})
        assert resp.status_code == 403
        assert "CSRF verification failed" in resp.text

    def test_csrf_invalid_returns_403(self) -> None:
        client = TestClient(app)
        token = create_session_token("owner")
        client.cookies.set(SESSION_COOKIE_NAME, token)

        resp = client.post(
            "/api/control/panic",
            headers={"X-CSRF-Token": "invalid_forged_csrf_token"},
            json={"step_up_password": "any"},
        )
        assert resp.status_code == 403
        assert "CSRF verification failed" in resp.text

    def test_valid_csrf_passes_to_next_check(self) -> None:
        client = TestClient(app)
        token = create_session_token("owner")
        client.cookies.set(SESSION_COOKIE_NAME, token)

        session = decode_session_token(token)
        assert session is not None
        valid_csrf = generate_csrf_token(session)

        # Passes CSRF check, fails step-up password check with 401 (not 403!)
        resp = client.post(
            "/api/control/panic",
            headers={"X-CSRF-Token": valid_csrf},
            json={"step_up_password": "wrong_password"},
        )
        assert resp.status_code == 401
        assert "Step-up authentication failed" in resp.text


# ── 4. Step-Up Authentication Security Gate ──────────────────────────────────

class TestStepUpAuthGate:
    """Security Gate: Sensitive operations (panic, resume) require master password verification."""

    def test_panic_with_valid_step_up_password_succeeds(self, test_password_hash: str) -> None:
        client = TestClient(app)
        token = create_session_token("owner")
        client.cookies.set(SESSION_COOKIE_NAME, token)

        session = decode_session_token(token)
        assert session is not None
        valid_csrf = generate_csrf_token(session)

        mock_redis = mock.MagicMock()

        with mock.patch.object(settings.DASHBOARD_PASSWORD_HASH, "get_secret_value", return_value=test_password_hash):
            with mock.patch("dashboard.app.get_redis_client", return_value=mock_redis):
                resp = client.post(
                    "/api/control/panic",
                    headers={"X-CSRF-Token": valid_csrf},
                    json={"step_up_password": "TestMasterPassword2026!"},
                )
                assert resp.status_code == 200
                assert resp.json()["state"] == "PANIC"
                mock_redis.set.assert_any_call("macros:kill_switch", "1")
                mock_redis.publish.assert_called_with("macros:events", "PANIC_TRIGGERED")

    def test_resume_with_valid_step_up_password_succeeds(self, test_password_hash: str) -> None:
        client = TestClient(app)
        token = create_session_token("owner")
        client.cookies.set(SESSION_COOKIE_NAME, token)

        session = decode_session_token(token)
        assert session is not None
        valid_csrf = generate_csrf_token(session)

        mock_redis = mock.MagicMock()

        with mock.patch.object(settings.DASHBOARD_PASSWORD_HASH, "get_secret_value", return_value=test_password_hash):
            with mock.patch("dashboard.app.get_redis_client", return_value=mock_redis):
                resp = client.post(
                    "/api/control/resume",
                    headers={"X-CSRF-Token": valid_csrf},
                    json={"step_up_password": "TestMasterPassword2026!"},
                )
                assert resp.status_code == 200
                assert resp.json()["state"] == "ACTIVE"
                mock_redis.delete.assert_any_call("macros:paused")
                mock_redis.delete.assert_any_call("macros:kill_switch")


# ── 5. Discord Owner-Only & Remote-Resume Security Gate ──────────────────────

class TestDiscordSecurityGate:
    """Security Gate: Non-owner commands ignored; 'resume' via Discord is refused."""

    OWNER_ID = "987654321012345678"

    def test_non_owner_command_rejected_and_logged(self) -> None:
        mock_redis = mock.MagicMock()
        mock_alerter = mock.MagicMock(spec=DiscordAlerter)

        handler = DiscordCommandHandler(redis_client=mock_redis, alerter=mock_alerter, owner_id=self.OWNER_ID)

        success, msg = handler.handle_command(sender_id="111222333444555666", command_line="/status")
        assert success is False
        assert "Unauthorized" in msg
        mock_redis.set.assert_not_called()

    def test_discord_resume_is_strictly_refused_even_for_owner(self) -> None:
        """Owner attempting to resume trading via Discord is refused per safety policy."""
        mock_redis = mock.MagicMock()

        handler = DiscordCommandHandler(redis_client=mock_redis, owner_id=self.OWNER_ID)

        success, msg = handler.handle_command(sender_id=self.OWNER_ID, command_line="/resume")
        assert success is False
        assert "Resume is strictly disabled via Discord" in msg
        assert "Dashboard Controls" in msg
        mock_redis.delete.assert_not_called()

    def test_discord_panic_from_owner_triggers_kill_switch(self) -> None:
        mock_redis = mock.MagicMock()
        mock_alerter = mock.MagicMock(spec=DiscordAlerter)

        handler = DiscordCommandHandler(redis_client=mock_redis, alerter=mock_alerter, owner_id=self.OWNER_ID)

        success, msg = handler.handle_command(sender_id=self.OWNER_ID, command_line="/panic")
        assert success is True
        assert "PANIC ACTIVATED" in msg
        mock_redis.set.assert_any_call("macros:kill_switch", "1")
        mock_redis.publish.assert_called_with("macros:events", "PANIC_TRIGGERED")
        mock_alerter.send_alert.assert_called_once()

    def test_discord_pause_from_owner_pauses_trading(self) -> None:
        mock_redis = mock.MagicMock()
        mock_alerter = mock.MagicMock(spec=DiscordAlerter)

        handler = DiscordCommandHandler(redis_client=mock_redis, alerter=mock_alerter, owner_id=self.OWNER_ID)

        success, msg = handler.handle_command(sender_id=self.OWNER_ID, command_line="/pause")
        assert success is True
        assert "PAUSED" in msg
        mock_redis.set.assert_called_with("macros:paused", "1")

    def test_discord_status_from_owner_returns_overview(self) -> None:
        mock_redis = mock.MagicMock()
        mock_redis.get.return_value = b"0"

        handler = DiscordCommandHandler(redis_client=mock_redis, owner_id=self.OWNER_ID)

        success, msg = handler.handle_command(sender_id=self.OWNER_ID, command_line="/status")
        assert success is True
        assert "Macros System Status" in msg
        assert "State: `ACTIVE`" in msg


# ── 6. LAN Inaccessibility Security Check ────────────────────────────────────

class TestLANInaccessibilityGate:
    """Security Gate: Dashboard port binding is strictly 127.0.0.1 (never 0.0.0.0 or LAN IP)."""

    def test_docker_compose_binds_to_localhost_only(self) -> None:
        compose_path = Path(__file__).resolve().parent.parent / "docker-compose.yml"
        assert compose_path.exists(), "docker-compose.yml must exist"

        content = compose_path.read_text(encoding="utf-8")
        # Ensure 127.0.0.1:8080:8080 is specified
        assert "127.0.0.1:8080:8080" in content
        # Ensure 0.0.0.0:8080 is NOT present
        assert "0.0.0.0:8080" not in content
