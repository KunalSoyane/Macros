"""
exec/main.py — macros-exec service entry point (Phase 0 skeleton).

Holds paper broker and position monitor (wired in Phase 2).
Does NOT hold the signing key — it only verifies HMAC signatures from risk-guard.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from config import log_startup_config, settings, validate_required_startup_env
from core.data.db import get_db_session
from login.upstox_login import get_redis_client
from utils.logging_filter import configure_logging_redaction

logger = logging.getLogger(__name__)


async def main() -> None:
    configure_logging_redaction(service_name="exec")
    validate_required_startup_env()

    logger.info("macros-exec starting")
    logger.info("config: %s", log_startup_config())

    # Log Redis freeze state at startup
    try:
        r_init = get_redis_client()
        if r_init:
            freeze_keys = [
                settings.GLOBAL_FREEZE_KEY,
                settings.LOSS_LIMIT_FREEZE_KEY,
                settings.DATA_FEED_FREEZE_KEY,
                "macros:kill_switch",
                "macros:paused",
                "macros:freeze:ip_mismatch",
            ]
            freeze_state = {}
            for k in freeze_keys:
                val = r_init.get(k)
                if isinstance(val, bytes):
                    val = val.decode("utf-8", errors="replace")
                freeze_state[k] = val
            logger.info("Startup Redis freeze state: %s", freeze_state)
    except Exception as fz_err:
        logger.debug("Could not log startup freeze state: %s", fz_err)

    if settings.MACROS_ENV == "live" or settings.LIVE_TRADING_ARMED:
        reasons: list[str] = []
        if not settings.LIVE_TRADING_ARMED:
            reasons.append("LIVE_TRADING_ARMED is false")
        if not getattr(settings, "LIVE_PHASE_L_CONFIRMED", False):
            reasons.append("LIVE_PHASE_L_CONFIRMED is false")

        # Preflight checks: DB & Redis
        try:
            from sqlalchemy import text
            with get_db_session() as session:
                session.execute(text("SELECT 1"))
        except Exception as db_exc:
            reasons.append(f"DB preflight failed: {db_exc}")

        try:
            r = get_redis_client()
            if not r or not r.ping():
                reasons.append("Redis ping failed")
            else:
                ip_freeze = r.get("macros:freeze:ip_mismatch")
                if ip_freeze:
                    if isinstance(ip_freeze, bytes):
                        ip_freeze = ip_freeze.decode("utf-8", errors="replace")
                    if getattr(settings, "MACROS_ENV", "paper") == "paper":
                        logger.warning(
                            "WARNING: IP mismatch freeze active (%s) in paper mode — proceeding without blocking paper execution.",
                            ip_freeze,
                        )
                    else:
                        reasons.append(f"IP mismatch freeze active: {ip_freeze}")
                ks_freeze = (
                    r.get(settings.LOSS_LIMIT_FREEZE_KEY)
                    or r.get("macros:kill_switch")
                    or r.get(settings.GLOBAL_FREEZE_KEY)
                    or r.get("macros:paused")
                )
                if ks_freeze:
                    if isinstance(ks_freeze, bytes):
                        ks_freeze = ks_freeze.decode("utf-8", errors="replace")
                    reasons.append(f"Kill-switch freeze active: {ks_freeze}")
        except Exception as r_exc:
            reasons.append(f"Redis preflight failed: {r_exc}")

        if reasons:
            logger.critical(
                "STARTUP REFUSED (LIVE_TRADING_ARMED=%s): %s",
                settings.LIVE_TRADING_ARMED,
                "; ".join(reasons),
            )
            sys.exit(1)

        logger.warning("⚠️ LIVE TRADING MODE IS ACTIVE — POSITION MANAGER ROUTING REAL ORDERS TO UPSTOX ⚠️")

    logger.info("macros-exec active — starting 30s PositionManager (Sniper)")

    from exec.position_manager import PositionManager
    manager = PositionManager()

    # Reconcile open positions with broker on live startup
    if settings.MACROS_ENV == "live":
        ok, reason = manager.reconcile_positions_with_broker()
        if not ok:
            logger.critical(
                "Startup broker reconciliation mismatch: %s — blocking new entries via Redis freeze but continuing position monitoring",
                reason,
            )

    monitor_interval = max(5, int(settings.MONITOR_SECONDS))

    while True:
        try:
            manager.scan_open_positions()
        except Exception as exc:
            logger.error("PositionManager error: %s", exc, exc_info=True)
        await asyncio.sleep(monitor_interval)


if __name__ == "__main__":
    asyncio.run(main())
