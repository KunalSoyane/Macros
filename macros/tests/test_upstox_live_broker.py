"""
tests/test_upstox_live_broker.py — Unit and integration tests for UpstoxLiveBroker.
"""

from __future__ import annotations

import hmac
import hashlib
import json
from unittest.mock import MagicMock, patch
import pytest

from exec.upstox_broker import UpstoxLiveBroker, BrokerAuthError
from exec.verifier import SignatureVerificationError
import time
from risk_guard.signer import sign_order


def _create_signed_order(symbol="RELIANCE", side="BUY", qty=10, price=2500.0, sl=2450.0, tp=2600.0):
    from config import settings
    key = settings.RISK_SIGNING_KEY.get_secret_value() or ("a" * 64)
    order_dict = {
        "order_id": "ord_test_live_001",
        "symbol": symbol,
        "side": side,
        "qty": qty,
        "price": price,
        "product": "MIS",
        "segment": "EQUITY",
        "leverage": 5.0,
        "order_type": "LIMIT",
        "sl": sl,
        "tp": tp,
        "idempotency_key": "idem_live_001",
        "ts": 1700000000,
    }
    order_dict["signature"] = sign_order(order_dict, key_hex=key)
    return order_dict
    order_dict["signature"] = sig
    return order_dict


def test_missing_access_token_raises():
    """Ensure missing access token raises BrokerAuthError and alerts Discord."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = None
    mock_alerter = MagicMock()

    from core.data.upstox_client import UPSTOX_SANDBOX_BASE
    broker = UpstoxLiveBroker(redis_client=mock_redis, alerter=mock_alerter, base_url=UPSTOX_SANDBOX_BASE)
    signed_order = _create_signed_order()

    with patch.dict("os.environ", {"UPSTOX_ACCESS_TOKEN": ""}, clear=False):
        with pytest.raises(BrokerAuthError) as exc:
            broker.execute_order(signed_order)
        assert "access token is missing" in str(exc.value)
        mock_alerter.send_alert.assert_called_once()


def test_invalid_signature_rejected():
    """Ensure tampered signature is rejected before broker API is called."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = b"test_token_123"
    mock_alerter = MagicMock()

    from core.data.upstox_client import UPSTOX_SANDBOX_BASE
    broker = UpstoxLiveBroker(redis_client=mock_redis, alerter=mock_alerter, base_url=UPSTOX_SANDBOX_BASE)
    signed_order = _create_signed_order()
    signed_order["signature"] = "deadbeef" * 8  # Corrupted signature

    with pytest.raises(SignatureVerificationError):
        broker.execute_order(signed_order)


def test_unresolved_instrument_rejected():
    """Ensure missing instrument key raises ValueError."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = b"test_token_123"
    mock_alerter = MagicMock()

    broker = UpstoxLiveBroker(redis_client=mock_redis, alerter=mock_alerter)
    signed_order = _create_signed_order(symbol="NONEXISTENT")

    with patch("exec.upstox_broker.check_ip_whitelist", return_value=True), \
         patch("exec.upstox_broker.resolve_instrument_key", return_value=None):
        with pytest.raises(ValueError) as exc:
            broker.execute_order(signed_order)
        assert "Cannot resolve official Upstox instrument key" in str(exc.value)


def test_successful_order_execution():
    """Test successful order placement, fill polling, SL/TP re-anchoring, and DB persistence."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = b"test_token_123"
    mock_alerter = MagicMock()

    from core.data.upstox_client import UPSTOX_SANDBOX_BASE
    broker = UpstoxLiveBroker(redis_client=mock_redis, alerter=mock_alerter, base_url=UPSTOX_SANDBOX_BASE)
    signed_order = _create_signed_order(price=2500.0, sl=2450.0, tp=2600.0)

    # Mock Upstox HTTP responses
    mock_post_resp = MagicMock()
    mock_post_resp.status_code = 200
    mock_post_resp.json.return_value = {
        "status": "success",
        "data": {"order_id": "24110200012345"},
    }

    mock_poll_resp = MagicMock()
    mock_poll_resp.status_code = 200
    # Simulate slight slippage: signal was 2500.0, fill was 2500.50
    mock_poll_resp.json.return_value = {
        "status": "success",
        "data": {
            "status": "complete",
            "average_price": 2500.50,
            "filled_quantity": 10,
        },
    }

    mock_session = MagicMock()
    mock_session.scalars.return_value.first.return_value = None

    with patch("exec.upstox_broker.check_ip_whitelist", return_value=True), \
         patch("exec.upstox_broker.resolve_instrument_key", return_value="NSE_EQ|INE002A01018"), \
         patch("httpx.Client.post", return_value=mock_post_resp) as mock_post, \
         patch("httpx.Client.get", return_value=mock_poll_resp), \
         patch("exec.upstox_broker.get_db_session") as mock_db, \
         patch("time.sleep"):

        mock_db.return_value.__enter__.return_value = mock_session

        res = broker.execute_order(signed_order)

        assert res["broker_order_id"] == "24110200012345"
        assert res["fill_price"] == 2500.50
        assert res["qty"] == 10
        # Re-anchored SL: 2500.50 - 50.0 = 2450.50
        # Re-anchored TP: 2500.50 + 100.0 = 2600.50
        assert res["reanchored_sl"] == 2450.50
        assert res["reanchored_tp"] == 2600.50
        assert res["status"] == "FILLED"

        # Verify POST payload sent to Upstox
        mock_post.assert_called_once()
        _, kwargs = mock_post.call_args
        payload = kwargs["json"]
        assert payload["instrument_token"] == "NSE_EQ|INE002A01018"
        assert payload["quantity"] == 10
        assert payload["product"] == "I"
        assert payload["transaction_type"] == "BUY"
        assert payload["order_type"] == "LIMIT"
        assert payload["price"] == 2500.0

        mock_alerter.send_alert.assert_called_once()


def test_order_rejection_by_broker():
    """Ensure broker API rejection records rejected order and sends alert."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = b"test_token_123"
    mock_alerter = MagicMock()

    from core.data.upstox_client import UPSTOX_SANDBOX_BASE
    broker = UpstoxLiveBroker(redis_client=mock_redis, alerter=mock_alerter, base_url=UPSTOX_SANDBOX_BASE)
    signed_order = _create_signed_order()

    mock_post_resp = MagicMock()
    mock_post_resp.status_code = 400
    mock_post_resp.json.return_value = {
        "status": "error",
        "errors": [{"message": "Insufficient funds"}],
    }

    mock_session = MagicMock()

    with patch("exec.upstox_broker.check_ip_whitelist", return_value=True), \
         patch("exec.upstox_broker.resolve_instrument_key", return_value="NSE_EQ|INE002A01018"), \
         patch("httpx.Client.post", return_value=mock_post_resp), \
         patch("exec.upstox_broker.get_db_session") as mock_db:

        mock_db.return_value.__enter__.return_value = mock_session

        with pytest.raises(RuntimeError) as exc:
            broker.execute_order(signed_order)

        assert "Upstox order placement rejected" in str(exc.value)
        mock_alerter.send_alert.assert_called_once()


def test_place_exit_order_success():
    """Test place_exit_order places market counter-order and confirms fill."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = b"test_token_123"
    mock_alerter = MagicMock()

    from core.data.upstox_client import UPSTOX_SANDBOX_BASE
    broker = UpstoxLiveBroker(redis_client=mock_redis, alerter=mock_alerter, base_url=UPSTOX_SANDBOX_BASE)

    mock_post_resp = MagicMock()
    mock_post_resp.status_code = 200
    mock_post_resp.json.return_value = {
        "status": "success",
        "data": {"order_id": "24110200099999"},
    }

    mock_poll_resp = MagicMock()
    mock_poll_resp.status_code = 200
    mock_poll_resp.json.return_value = {
        "status": "success",
        "data": {
            "status": "complete",
            "average_price": 2550.0,
            "filled_quantity": 10,
        },
    }

    with patch("exec.upstox_broker.check_ip_whitelist", return_value=True), \
         patch("exec.upstox_broker.resolve_instrument_key", return_value="NSE_EQ|INE002A01018"), \
         patch("httpx.Client.post", return_value=mock_post_resp) as mock_post, \
         patch("httpx.Client.get", return_value=mock_poll_resp), \
         patch("time.sleep"):

        ok, msg, fill_price = broker.place_exit_order(
            position_id=1,
            symbol="RELIANCE",
            side="LONG",
            quantity=10,
            exit_price=2550.0,
            reason="TAKE_PROFIT",
        )

        assert ok is True
        assert fill_price == 2550.0
        # Counter-order for LONG exit is SELL
        mock_post.assert_called_once()
        _, kwargs = mock_post.call_args
        assert kwargs["json"]["transaction_type"] == "SELL"
        assert kwargs["json"]["order_type"] == "MARKET"
