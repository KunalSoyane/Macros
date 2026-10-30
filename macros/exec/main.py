"""
exec/main.py — macros-exec service entry point (Phase 0 skeleton).

Holds paper broker and position monitor (wired in Phase 2).
Does NOT hold the signing key — it only verifies HMAC signatures from risk-guard.
"""

from __future__ import annotations

import asyncio
import logging

from config import log_startup_config, settings
from utils.logging_filter import configure_logging_redaction

logger = logging.getLogger(__name__)


async def main() -> None:
    configure_logging_redaction(service_name="exec")

    logger.info('"macros-exec starting"')
    logger.info('"config: %s"', log_startup_config())
    logger.info('"macros-exec active — starting 30s PositionManager (Sniper)"')

    from exec.position_manager import PositionManager
    manager = PositionManager()

    monitor_interval = max(5, int(settings.MONITOR_SECONDS))

    while True:
        try:
            manager.scan_open_positions()
        except Exception as exc:
            logger.error('"PositionManager error: %s"', exc, exc_info=True)
        await asyncio.sleep(monitor_interval)


if __name__ == "__main__":
    asyncio.run(main())
