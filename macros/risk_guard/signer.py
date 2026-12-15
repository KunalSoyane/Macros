"""
risk_guard/signer.py — HMAC-SHA256 signature generation for approved orders.

Security requirement (STRIDE T-03):
- Only risk-guard holds the signing key to sign orders.
- Orders without a valid HMAC signature are rejected by macros-exec.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Any

from config import settings

logger = logging.getLogger(__name__)


def get_canonical_payload(order_dict: dict[str, Any]) -> bytes:
    """Generate deterministic byte representation of order fields for HMAC signing."""
    # Ensure consistent keys and types
    fields = {
        "order_id": str(order_dict.get("order_id", "")),
        "symbol": str(order_dict.get("symbol", "")),
        "side": str(order_dict.get("side", "")).upper(),
        "qty": int(order_dict.get("qty", 0)),
        "price": float(order_dict.get("price", 0.0)),
        "order_type": str(order_dict.get("order_type", "MARKET")).upper(),
        "product": str(order_dict.get("product", "MIS")).upper(),
        "ts": int(order_dict.get("ts", int(time.time()))),
    }
    canonical_json = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return canonical_json.encode("utf-8")


def sign_order(order_dict: dict[str, Any], key_hex: str | None = None) -> str:
    """
    Sign order payload using HMAC-SHA256.
    Returns 64-character hex signature.
    """
    key_str = key_hex or (settings.RISK_SIGNING_KEY.get_secret_value() if settings and settings.RISK_SIGNING_KEY.get_secret_value() else ("a" * 64 if getattr(settings, "MACROS_ENV", "paper") == "paper" else ""))
    if not key_str:
        raise ValueError("RISK_SIGNING_KEY is empty; cannot sign order.")

    key_bytes = key_str.encode("utf-8")
    payload_bytes = get_canonical_payload(order_dict)

    signature = hmac.new(key_bytes, payload_bytes, hashlib.sha256).hexdigest()
    return signature


def build_signed_order(order_dict: dict[str, Any], key_hex: str | None = None) -> dict[str, Any]:
    """Attach canonical timestamp and signature to order."""
    signed = dict(order_dict)
    if "ts" not in signed:
        signed["ts"] = int(time.time())
    sig = sign_order(signed, key_hex=key_hex)
    signed["signature"] = sig
    return signed
