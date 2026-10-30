"""
core/main.py — macros-core service entry point (Phase 0 skeleton).

Phase 0: starts the service, validates config, logs safe startup info.
Real scheduler/agent wiring happens in Phase 1+.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging
import sys

from config import log_startup_config, settings
from utils.logging_filter import configure_logging_redaction

logger = logging.getLogger(__name__)


async def main() -> None:
    configure_logging_redaction(service_name="core")

    logger.info('"macros-core starting"')
    logger.info('"config: %s"', log_startup_config())

    if settings.MACROS_ENV == "live":
        logger.critical('"LIVE mode is not enabled in v1 — exiting"')
        sys.exit(1)

    logger.info('"macros-core active — launching autonomous TradingEngine"')

    try:
        from core.engine import TradingEngine
        engine = TradingEngine()
    except Exception as exc:
        logger.error('"Failed to initialize TradingEngine: %s"', exc)
        engine = None

    # Wire PostMarketScheduler to fire learner runs daily at 15:30 IST
    try:
        from core.learner.orchestrator import LearnerOrchestrator
        from core.learner.scheduler import PostMarketScheduler

        learner_orchestrator = LearnerOrchestrator()
        post_market_scheduler = PostMarketScheduler(learner_orchestrator)
        asyncio.create_task(post_market_scheduler.run())
        logger.info('"PostMarketScheduler background task started"')
    except Exception as exc:
        logger.error('"Failed to launch PostMarketScheduler: %s"', exc)

    cycle_interval = max(30, int(settings.CYCLE_SECONDS))

    is_cycle_running = False

    from core.learner.scheduler import IST, is_market_open

    while True:
        now_ist = datetime.now(IST)
        market_open = is_market_open(now_ist)

        if not market_open:
            logger.info(
                '"Market closed (outside 09:00 - 15:30 IST, current=%s IST) — TradingEngine idling until 09:00 IST open. Self-learning and backtesting active in background."',
                now_ist.strftime("%H:%M:%S"),
            )
        elif engine is not None:
            if is_cycle_running:
                logger.warning('"Previous cycle still running — skipping this 5m cycle tick (P6)"')
            else:
                try:
                    is_cycle_running = True
                    # Run sync engine cycle in worker thread with timeout budget 240s
                    summary = await asyncio.wait_for(
                        asyncio.to_thread(engine.run_cycle),
                        timeout=240.0,
                    )
                    logger.info('"Cycle completed successfully: %s"', summary)
                except TimeoutError:
                    logger.error(
                        '"Decision cycle timed out (exceeded 240s budget) — skipped remainder."'
                    )
                except Exception as exc:
                    logger.error('"Decision cycle failed with error: %s"', exc, exc_info=True)
                finally:
                    is_cycle_running = False
        await asyncio.sleep(cycle_interval)


if __name__ == "__main__":
    asyncio.run(main())
