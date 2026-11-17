"""
exec/main.py — macros-exec service entry point (Phase 0 skeleton).

Holds paper broker and position monitor (wired in Phase 2).
Does NOT hold the signing key — it only verifies HMAC signatures from risk-guard.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from config import log_startup_config, settings
from utils.logging_filter import configure_logging_redaction

logger = logging.getLogger(__name__)


async def main() -> None:
    configure_logging_redaction(service_name="exec")

    logger.info("macros-exec starting")
    logger.info("config: %s", log_startup_config())

    if settings.MACROS_ENV == "live" or settings.LIVE_TRADING_ARMED:
        reasons: list[str] = []
        if not settings.LIVE_TRADING_ARMED:
            reasons.append("LIVE_TRADING_ARMED is false")
        if not getattr(settings, "LIVE_PHASE_L_CONFIRMED", False):
            reasons.append("LIVE_PHASE_L_CONFIRMED is false")

        # Preflight checks: DB & Redis
        try:
            from core.data.db import get_db_session
            from sqlalchemy import text
            with get_db_session() as session:
                session.execute(text("SELECT 1"))
        except Exception as db_exc:
            reasons.append(f"DB preflight failed: {db_exc}")

        try:
            from login.upstox_login import get_redis_client
            r = get_redis_client()
            if not r or not r.ping():
                reasons.append("Redis ping failed")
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

    monitor_interval = max(5, int(settings.MONITOR_SECONDS))

    while True:
        try:
            manager.scan_open_positions()
        except Exception as exc:
            logger.error("PositionManager error: %s", exc, exc_info=True)
        await asyncio.sleep(monitor_interval)


if __name__ == "__main__":
    asyncio.run(main())
