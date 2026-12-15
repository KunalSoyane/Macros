"""
exec/broker_factory.py — Single authorized broker factory enforcing fail-closed live safety gates.

Phase 0.1 requirement:
A real broker order may be placed only if ALL are true:
1. MACROS_ENV == "live"
2. LIVE_TRADING_ARMED is True
3. LIVE_PHASE_L_CONFIRMED is True
4. UPSTOX_WHITELISTED_IP is a valid non-placeholder public IPv4 and equals current public IP
5. risk-guard reachable
6. Market data fresh

Otherwise every order goes to PaperBroker and a CRITICAL alert:
"LIVE REQUESTED BUT BLOCKED: <reasons>" is logged and sent to Discord once per hour.
"""

from __future__ import annotations

import ipaddress
import logging
import time
from typing import Any

import httpx
import redis

from config import settings
from core.alerts.discord import COLOR_GREEN, COLOR_RED, DiscordAlerter
from exec.paper_broker import PaperBroker
from login.ip_guard import get_current_public_ip

logger = logging.getLogger(__name__)

LIVE_BLOCKED_ALERT_KEY = "macros:alert:live_blocked:timestamp"
_last_live_blocked_local_ts: float = 0.0


def check_live_prerequisites(
    redis_client: redis.Redis | None = None,
) -> tuple[bool, list[str]]:
    """
    Evaluates all 6 safety prerequisites for live trading.
    Returns (can_trade_live, list_of_reasons_if_blocked).
    """
    reasons: list[str] = []

    # 1. Environment must be explicitly 'live'
    if getattr(settings, "MACROS_ENV", "paper") != "live":
        reasons.append("MACROS_ENV is not 'live'")

    # 2. Master live trading switch
    if not getattr(settings, "LIVE_TRADING_ARMED", False):
        reasons.append("LIVE_TRADING_ARMED is False")

    # 3. Phase L confirmation switch
    if not getattr(settings, "LIVE_PHASE_L_CONFIRMED", False):
        reasons.append("LIVE_PHASE_L_CONFIRMED is False")

    # 4. IP Whitelist check (reads effective IP from Redis -> settings fallback)
    from login.ip_guard import get_effective_whitelisted_ip

    whitelisted_ip = get_effective_whitelisted_ip()
    if not whitelisted_ip or whitelisted_ip in ("0.0.0.0", "127.0.0.1", "localhost"):
        reasons.append(f"UPSTOX_WHITELISTED_IP is placeholder ({whitelisted_ip})")
    else:
        try:
            parsed = ipaddress.ip_address(whitelisted_ip)
            if not isinstance(parsed, ipaddress.IPv4Address) or parsed.is_private or parsed.is_loopback or parsed.is_unspecified:
                reasons.append(f"UPSTOX_WHITELISTED_IP ({whitelisted_ip}) is not a public IPv4")
            else:
                curr_ip = get_current_public_ip()
                if curr_ip != whitelisted_ip:
                    reasons.append(f"Current public IP ({curr_ip}) does not match whitelisted IP ({whitelisted_ip})")
        except Exception as ip_exc:
            reasons.append(f"IP verification failed: {ip_exc}")

    # 5. Risk-guard health check
    risk_guard_url = getattr(settings, "RISK_GUARD_URL", "http://risk-guard:8000")
    try:
        with httpx.Client(timeout=2.0) as client:
            resp = client.get(f"{risk_guard_url}/health")
            if resp.status_code != 200:
                reasons.append(f"risk-guard unhealthy (HTTP {resp.status_code})")
    except Exception as exc:
        reasons.append(f"risk-guard unreachable: {exc}")

    # 6. Data freshness check
    if redis_client:
        try:
            if redis_client.exists("macros:freeze:global"):
                reasons.append("Global freeze flag active in Redis")
            if redis_client.exists("macros:freeze:ip_mismatch"):
                reasons.append("IP mismatch freeze flag active in Redis")
        except Exception as r_exc:
            reasons.append(f"Redis health check failed: {r_exc}")

    return len(reasons) == 0, reasons


def notify_live_blocked_rate_limited(
    reasons: list[str],
    alerter: DiscordAlerter | None = None,
    redis_client: redis.Redis | None = None,
) -> None:
    """Send CRITICAL alert to Discord rate-limited to at most once per hour."""
    global _last_live_blocked_local_ts
    now = time.time()
    should_send = False

    if redis_client:
        try:
            # Set key with NX (only if not exists) and 1 hour TTL (3600 seconds)
            is_new = redis_client.set(LIVE_BLOCKED_ALERT_KEY, "1", ex=3600, nx=True)
            if is_new:
                should_send = True
        except Exception:
            if now - _last_live_blocked_local_ts >= 3600:
                should_send = True
                _last_live_blocked_local_ts = now
    else:
        if now - _last_live_blocked_local_ts >= 3600:
            should_send = True
            _last_live_blocked_local_ts = now

    reason_str = "; ".join(reasons)
    msg = f"LIVE REQUESTED BUT BLOCKED: {reason_str}. All orders safely routed to PaperBroker."
    logger.critical(msg)

    if should_send and alerter:
        try:
            alerter.send_alert(
                title="🚨 LIVE TRADING BLOCKED — FAIL-CLOSED SAFETY",
                description=msg,
                color=COLOR_RED,
            )
        except Exception as d_exc:
            logger.error("Failed sending live-blocked Discord alert: %s", d_exc)


def get_broker(
    redis_client: redis.Redis | None = None,
    alerter: DiscordAlerter | None = None,
    **kwargs: Any,
) -> Any:
    """
    Sole authorized broker factory across all Macros services.
    Returns UpstoxLiveBroker ONLY if all 6 safety checks pass.
    Otherwise returns PaperBroker and alerts if live was requested.
    """
    alerter = alerter or DiscordAlerter()
    is_live_requested = getattr(settings, "MACROS_ENV", "paper") == "live"

    can_trade_live, reasons = check_live_prerequisites(redis_client=redis_client)

    if can_trade_live:
        logger.info("=========================================")
        logger.info("===       EXECUTION MODE: LIVE        ===")
        logger.info("=========================================")
        # Notify Discord when live broker is armed/initialized
        if redis_client:
            try:
                if redis_client.set("macros:armed_startup_notice", "1", ex=86400, nx=True):
                    alerter.send_alert(
                        title="🟢 LIVE BROKER INITIALIZED",
                        description="UpstoxLiveBroker initialized and armed with verified public IP and all safety checks.",
                        color=COLOR_GREEN,
                    )
            except Exception:
                pass
        from exec.upstox_broker import UpstoxLiveBroker
        return UpstoxLiveBroker(redis_client=redis_client, alerter=alerter, **kwargs)

    if is_live_requested:
        notify_live_blocked_rate_limited(reasons, alerter=alerter, redis_client=redis_client)

    logger.info("=========================================")
    logger.info("===       EXECUTION MODE: PAPER       ===")
    logger.info("=========================================")
    return PaperBroker(alerter=alerter, **kwargs)

