"""
tests/test_signing_isolation.py - Tests for P1 signing isolation & risk-guard service.

All Redis calls are mocked so these tests run without a docker environment.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from config import settings
from exec.verifier import verify_order_signature

# ---------------------------------------------------------------------------
# Shared fixture: mock Redis so RiskGuard.__init__ / KillSwitchMonitor don't
# try to connect to the 'redis' hostname that only exists inside docker.
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def mock_redis() -> MagicMock:
    """Patch get_redis_client everywhere it is imported, return a MagicMock."""
    fake_redis = MagicMock()
    # kill-switch key not set → entries are allowed
    fake_redis.get.return_value = None
    with (
        patch("login.upstox_login.get_redis_client", return_value=fake_redis),
        patch("risk_guard.killswitch.get_redis_client", return_value=fake_redis),
        patch("risk_guard.guard.get_redis_client", return_value=fake_redis),
    ):
        yield fake_redis


@pytest.fixture
def client(mock_redis: MagicMock) -> TestClient:  # noqa: ARG001
    # Import app *after* the mock is in place so RiskGuard.__init__ sees mock
    from risk_guard.main import app  # noqa: PLC0415

    return TestClient(app)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_risk_guard_health(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json().get("status") == "healthy"


def test_risk_guard_evaluates_and_signs_order(client: TestClient) -> None:
    payload = {
        "proposal": {
            "proposal_id": "test_prop_001",
            "symbol": "SOLUSDT",
            "strategy": "momentum",
            "side": "BUY",
            "qty": 54,
            "price": 182.30,
            "sl": 181.07,
            "tp": 185.01,
            "product": "CNC",
            "segment": "CRYPTO",
            "leverage": 1.0,
        },
        "current_equity": 10000.0,
        "current_daily_pnl": 0.0,
        "current_open_positions": 0,
        "available_cash": 10000.0,
    }

    resp = client.post("/evaluate_proposal", json=payload)
    assert resp.status_code == 200
    data = resp.json()

    assert data["verdict"] in ("APPROVED", "SHRUNK")
    assert data["approved_qty"] > 0
    signed_order = data["signed_order"]
    assert signed_order is not None
    assert "signature" in signed_order

    # Verify the HMAC signature using the verifier (exec container logic)
    signing_key = settings.RISK_SIGNING_KEY.get_secret_value()
    assert verify_order_signature(signed_order, key_hex=signing_key) is True


def test_risk_guard_rejects_invalid_proposal(client: TestClient) -> None:
    """CNC short selling is forbidden by the compliance validator."""
    payload = {
        "proposal": {
            "proposal_id": "test_prop_002",
            "symbol": "SOLUSDT",
            "strategy": "momentum",
            "side": "SELL",
            "qty": 54,
            "price": 182.30,
            "sl": 185.00,
            "tp": 180.00,
            "product": "CNC",
            "segment": "CRYPTO",
            "leverage": 1.0,
        },
        "current_equity": 10000.0,
        "current_daily_pnl": 0.0,
        "current_open_positions": 0,
        "available_cash": 10000.0,
    }

    resp = client.post("/evaluate_proposal", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert data["verdict"] == "REJECTED"
    assert data["signed_order"] is None
    assert data["reason"] is not None
    # Compliance should mention short selling / delivery restriction
    assert any(
        kw in (data["reason"] or "").lower()
        for kw in ("short", "cnc", "delivery", "sell")
    )


def test_remote_risk_client_interface(
    mock_redis: MagicMock,  # noqa: ARG001
    client: TestClient,
) -> None:
    """RemoteRiskGuardClient returns the correct (verdict, qty, reason, order) tuple."""
    from risk_guard.client import RemoteRiskGuardClient  # noqa: PLC0415

    remote_client = RemoteRiskGuardClient(base_url="http://testserver")

    # Route the httpx call through Starlette's TestClient transport
    def mock_post(url: str, json: dict, **_kwargs: object):  # type: ignore[type-arg]
        endpoint = url.replace("http://testserver", "")
        return client.post(endpoint, json=json)

    remote_client._http.post = mock_post  # type: ignore[method-assign]

    verdict, approved_qty, reason, signed_order = remote_client.evaluate_proposal(
        proposal={
            "proposal_id": "test_prop_003",
            "symbol": "SOLUSDT",
            "strategy": "momentum",
            "side": "BUY",
            "qty": 54,
            "price": 182.30,
            "sl": 181.07,
            "tp": 185.01,
            "product": "CNC",
            "segment": "CRYPTO",
            "leverage": 1.0,
        },
        current_equity=10000.0,
        current_daily_pnl=0.0,
        current_open_positions=0,
        available_cash=10000.0,
    )

    assert verdict in ("APPROVED", "SHRUNK")
    assert approved_qty > 0
    assert signed_order is not None
    assert "signature" in signed_order
    _ = reason  # may be None or a note on shrink — no assertion needed
