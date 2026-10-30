"""
exec/verifier.py — HMAC-SHA256 signature verification for orders.

Security requirement (STRIDE T-03):
- macros-exec verifies the HMAC signature of every incoming order against RISK_SIGNING_KEY.
- Unsigned or tampered orders are rejected and recorded in audit_log.
"""

from __future__ import annotations

import hmac
import logging
from typing import Any

from config import settings
from core.data.db import get_db_session
from core.data.models import AuditLog
from risk_guard.signer import sign_order

logger = logging.getLogger(__name__)


class SignatureVerificationError(ValueError):
    """Raised when an order fails HMAC signature verification."""
    pass


def verify_order_signature(order_dict: dict[str, Any], key_hex: str | None = None) -> bool:
    """
    Verify the HMAC-SHA256 signature of an order.
    Returns True if valid.
    Raises SignatureVerificationError and records in audit_log if invalid.
    """
    signature = order_dict.get("signature")
    order_id = str(order_dict.get("order_id", "unknown"))

    if not signature:
        logger.error("SECURITY ALERT: Order %s rejected — missing signature.", order_id)
        _log_verification_failure(order_id, reason="missing_signature", order_data=order_dict)
        raise SignatureVerificationError(f"Order {order_id} is unsigned.")

    key_str = key_hex or settings.RISK_SIGNING_KEY.get_secret_value()
    if not key_str:
        # Isolated container mode (STRIDE T-03): macros-core does not hold the signing key.
        # Delegate cryptographic verification to the isolated risk-guard service via HTTP.
        risk_guard_url = getattr(settings, "RISK_GUARD_URL", "")
        if risk_guard_url:
            try:
                from risk_guard.client import RemoteRiskGuardClient
                client = RemoteRiskGuardClient(base_url=risk_guard_url)
                if client.verify_order(order_dict):
                    return True
                logger.error("SECURITY ALERT: Order %s rejected — signature invalid via risk-guard.", order_id)
                _log_verification_failure(order_id, reason="remote_signature_invalid", order_data=order_dict)
                raise SignatureVerificationError(f"Order {order_id} signature invalid. Order rejected.")
            except SignatureVerificationError:
                raise
            except Exception as exc:
                logger.error("Remote signature verification failed: %s", exc)
                _log_verification_failure(order_id, reason="remote_verification_error", order_data=order_dict)
                raise SignatureVerificationError(f"Remote signature check failed: {exc}") from exc

        logger.error("SECURITY ALERT: Cannot verify order — RISK_SIGNING_KEY not configured in exec.")
        _log_verification_failure(order_id, reason="key_not_configured", order_data=order_dict)
        raise SignatureVerificationError("Signing key not configured.")

    try:
        expected_sig = sign_order(order_dict, key_hex=key_str)
    except Exception as exc:
        logger.error("Signature calculation failed: %s", exc)
        _log_verification_failure(order_id, reason="calculation_error", order_data=order_dict)
        raise SignatureVerificationError(f"Signature check failed: {exc}") from exc

    if not hmac.compare_digest(str(signature), expected_sig):
        logger.error("SECURITY ALERT: Order %s signature mismatch! Possible payload tampering.", order_id)
        _log_verification_failure(order_id, reason="signature_mismatch_tampered", order_data=order_dict)
        raise SignatureVerificationError(f"Order {order_id} signature invalid. Order rejected.")

    return True


def _log_verification_failure(order_id: str, reason: str, order_data: dict[str, Any]) -> None:
    """Record rejected order event in append-only audit_log."""
    try:
        with get_db_session() as session:
            # Redact signature or sensitive values if any
            safe_payload = {k: v for k, v in order_data.items() if k != "signature"}
            safe_payload["reason"] = reason
            session.add(
                AuditLog(
                    actor="exec_verifier",
                    action="order_signature_rejected",
                    payload=safe_payload,
                    status="REJECTED",
                )
            )
    except Exception as exc:
        logger.error("Failed to write verification rejection to audit_log: %s", exc)
