"""
core/learner/main.py — Standalone macros-learner service entry point.

Runs the post-market learning cycle (15:30 IST) and continuous off-market backtesting &
parameter optimization sweeps independently of the intraday macros-core trading engine.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from typing import Any

from config import log_startup_config, settings, validate_required_startup_env
from core.learner.orchestrator import LearnerOrchestrator
from core.learner.scheduler import PostMarketScheduler
from utils.logging_filter import configure_logging_redaction

logger = logging.getLogger(__name__)


async def main() -> None:
    configure_logging_redaction(service_name="learner")
    validate_required_startup_env()

    logger.info("macros-learner starting")
    logger.info("config: %s", log_startup_config())

    try:
        orchestrator = LearnerOrchestrator()
        scheduler = PostMarketScheduler(orchestrator)
    except Exception as exc:
        logger.critical("Failed to initialize LearnerOrchestrator/Scheduler: %s", exc, exc_info=True)
        sys.exit(1)

    if sys.platform != "win32":
        try:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                try:
                    loop.add_signal_handler(sig, lambda: scheduler.stop())
                except (NotImplementedError, RuntimeError, AttributeError):
                    pass
        except Exception:
            pass

    logger.info("macros-learner active — starting PostMarketScheduler loop")
    try:
        await scheduler.run()
    except asyncio.CancelledError:
        logger.info("macros-learner scheduler task cancelled")
    except Exception as exc:
        logger.error("macros-learner encountered unhandled error: %s", exc, exc_info=True)
    finally:
        logger.info("macros-learner shutdown complete")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("macros-learner interrupted by keyboard — exiting")
