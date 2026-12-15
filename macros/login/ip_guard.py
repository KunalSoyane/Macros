"""
login/ip_guard.py — Static IP verification guard for Upstox broker connections.

Security requirement (T-05 / Gate 4):
- Detects if current public IP differs from UPSTOX_WHITELISTED_IP.
- If mismatch detected: freezes new entries via Redis flag and logs audit entry.
"""

from __future__ import annotations

import logging

import httpx
import redis

from config import settings
from core.data.db import get_db_session
from core.data.models import AuditLog

logger = logging.getLogger(__name__)

IP_FREEZE_REDIS_KEY = "macros:freeze:ip_mismatch"


def get_current_public_ip(timeout_sec: float = 5.0) -> str:
    """Fetch current public IPv4 address from reliable IP echoes."""
    endpoints = [
        "https://api.ipify.org?format=json",
        "https://ifconfig.me/ip",
        "https://icanhazip.com",
    ]
    for url in endpoints:
        try:
            with httpx.Client(timeout=timeout_sec) as client:
                resp = client.get(url)
                if resp.status_code == 200:
                    text = resp.text.strip()
                    ct = resp.headers.get("content-type", "")
                    if "ip" in ct or "json" in ct:
                        try:
                            return str(resp.json().get("ip", text)).strip()
                        except Exception as parse_err:
                            logger.debug("Failed parsing IP response from %s: %s", url, parse_err)
                    return text.split("\n")[0].strip()
        except Exception as exc:
            logger.debug("Failed to query IP service %s: %s", url, exc)
            continue
    raise RuntimeError("Unable to determine current public IP from any external service.")


def get_effective_whitelisted_ip(redis_client: redis.Redis | None = None) -> str:
    """Return effective whitelisted IP from Redis or settings."""
    if redis_client is not None:
        try:
            val = redis_client.get("macros:config:upstox_whitelisted_ip")
            if val:
                return val.decode("utf-8") if isinstance(val, bytes) else str(val)
        except Exception:
            pass
    return str(getattr(settings, "UPSTOX_WHITELISTED_IP", "")).strip()


def check_ip_whitelist(
    current_ip: str | None = None,
    whitelisted_ip: str | None = None,
    redis_client: redis.Redis | None = None,
) -> bool:
    """
    Validate current public IP against UPSTOX_WHITELISTED_IP.
    If mismatch occurs:
      - Live mode: Sets IP_FREEZE_REDIS_KEY flag in Redis, records audit log, returns False.
      - Paper mode: Logs warning and returns True (does not freeze paper execution).
    """
    target_whitelisted = whitelisted_ip or get_effective_whitelisted_ip(redis_client)
    is_live = getattr(settings, "MACROS_ENV", "paper") == "live"

    # Handle 0.0.0.0 / local / unset whitelist explicitly (P7)
    if target_whitelisted in ("0.0.0.0", "127.0.0.1", ""):  # noqa: S104
        if is_live:
            logger.error(
                "CRITICAL: UPSTOX_WHITELISTED_IP=%s is invalid for live trading! Freezing.",
                target_whitelisted,
            )
            _trigger_ip_freeze(
                "0.0.0.0", target_whitelisted, redis_client, reason="wildcard_ip_in_live"  # noqa: S104
            )
            return False
        logger.warning(
            "WARNING: UPSTOX_WHITELISTED_IP=%s (wildcard/unset) in %s mode. "
            "Skipping IP match check — not safe for live trading.",
            target_whitelisted,
            getattr(settings, "MACROS_ENV", "paper"),
        )
        return True

    if current_ip is None:
        try:
            current_ip = get_current_public_ip()
        except Exception as exc:
            logger.warning("Could not determine public IP (%s)", exc)
            if is_live:
                _trigger_ip_freeze(
                    "unknown", target_whitelisted, redis_client, reason="ip_lookup_failed"
                )
                return False
            return True

    if current_ip != target_whitelisted:
        if is_live:
            logger.error(
                "CRITICAL: Public IP mismatch! Current IP=%s, Whitelisted IP=%s. Freezing trading.",
                current_ip,
                target_whitelisted,
            )
            _trigger_ip_freeze(current_ip, target_whitelisted, redis_client, reason="ip_mismatch")
            return False
        else:
            logger.warning(
                "WARNING: Public IP mismatch in %s mode (Current IP=%s, Whitelisted IP=%s). Proceeding without freeze in paper mode.",
                getattr(settings, "MACROS_ENV", "paper"),
                current_ip,
                target_whitelisted,
            )
            return True

    # Clear freeze flag if IP matches
    if redis_client is not None:
        try:
            redis_client.delete(IP_FREEZE_REDIS_KEY)
        except Exception as exc:
            logger.warning("Failed to clear IP freeze flag in Redis: %s", exc)

    logger.info("Public IP verified successfully against whitelist.")
    return True


def _trigger_ip_freeze(
    current_ip: str,
    whitelisted_ip: str,
    redis_client: redis.Redis | None,
    reason: str = "ip_mismatch",
) -> None:
    """Activate entry freeze in Redis and record in audit_log."""
    if redis_client is not None:
        try:
            redis_client.set(IP_FREEZE_REDIS_KEY, "FROZEN_IP_MISMATCH")
        except Exception as exc:
            logger.error("Failed to write IP freeze flag to Redis: %s", exc)

    try:
        with get_db_session() as session:
            log_entry = AuditLog(
                actor="ip_guard",
                action="ip_freeze_triggered",
                payload={
                    "reason": reason,
                    "current_ip": current_ip,
                    "whitelisted_ip": whitelisted_ip,
                },
                status="REJECTED",
            )
            session.add(log_entry)
    except Exception as exc:
        logger.error("Failed to record IP freeze in audit_log: %s", exc)
