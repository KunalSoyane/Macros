"""core/learner/scheduler.py - Post-market daily tuning & continuous off-market backtesting scheduler.

Triggers LearnerOrchestrator daily after 15:30 IST equity market close.
If started after 15:30 IST (e.g. at 7 PM) or during off-market hours:
  - Immediately executes the daily post-market cycle.
  - Runs continuous idle backtesting & threshold optimization sweeps until the bot is turned off or until 09:00 IST.
Runs as a background asyncio task inside macros-core.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.learner.orchestrator import LearnerOrchestrator

logger = logging.getLogger(__name__)

# Indian Standard Time (UTC+05:30)
IST = timezone(timedelta(hours=5, minutes=30))
MARKET_OPEN_TIME = time(9, 0, 0)
MARKET_CLOSE_TIME = time(15, 30, 0)


def is_market_open(now: datetime | None = None) -> bool:
    """Return True if currently within equity market trading hours (09:00 - 15:30 IST Mon-Fri)."""
    now = now or datetime.now(IST)
    if now.weekday() >= 5:  # Saturday or Sunday
        return False
    return MARKET_OPEN_TIME <= now.time() < MARKET_CLOSE_TIME


class PostMarketScheduler:
    """Schedules and executes the autonomous learner run at 15:30 IST daily,
    and runs continuous idle backtesting & threshold optimization during off-market hours.
    """

    def __init__(self, orchestrator: LearnerOrchestrator) -> None:
        self.orchestrator = orchestrator
        self._running = False

    async def run(self) -> None:
        """Background loop handling:
        1. 09:00 - 15:30 IST: wait for market close.
        2. >= 15:30 IST or off-hours start: trigger post-market learner run_once().
        3. 15:30 - 09:00 IST: continuous idle backtesting and threshold optimization until bot is turned off.
        """
        self._running = True
        logger.info(
            "PostMarketScheduler: active - runs daily at 15:30 IST + continuous off-market backtesting"
        )

        last_daily_run_date: date | None = None

        while self._running:
            now_ist = datetime.now(IST)

            # If market is currently open (09:00 - 15:30 IST Mon-Fri), wait for 15:30 IST trigger
            if is_market_open(now_ist):
                wait_secs = self._secs_until_next_trigger()
                next_ist = now_ist + timedelta(seconds=wait_secs)
                logger.info(
                    "PostMarketScheduler: market open (09:00-15:30 IST) — next learner run in %.0fs (~ %s IST)",
                    wait_secs,
                    next_ist.strftime("%Y-%m-%d %H:%M:%S"),
                )
                try:
                    await asyncio.sleep(wait_secs)
                except asyncio.CancelledError:
                    logger.info("PostMarketScheduler: sleep cancelled - shutting down")
                    break

            if not self._running:
                break

            # If off-market (>= 15:30 IST or weekends or < 09:00 IST):
            today_date = now_ist.date()

            # 1. Run primary daily post-market learning cycle once per day
            if last_daily_run_date != today_date:
                logger.info(
                    "PostMarketScheduler: post-market active (current=%s IST) — triggering daily learner cycle",
                    now_ist.strftime("%H:%M:%S"),
                )
                try:
                    res = await self.orchestrator.run_once()
                    logger.info(
                        "PostMarketScheduler: daily learner cycle finished: %s",
                        res.get("status"),
                    )
                    last_daily_run_date = today_date
                except Exception as exc:
                    logger.error(
                        "PostMarketScheduler: learner execution failed: %s", exc, exc_info=True
                    )

            if not self._running:
                break

            # 2. Continuous off-market strategy backtesting and threshold optimization
            # Runs continuously during off-market hours until bot is turned off or market opens
            if not is_market_open(datetime.now(IST)):
                try:
                    logger.info(
                        "PostMarketScheduler: running off-market strategy backtesting & threshold optimization..."
                    )
                    if hasattr(self.orchestrator, "run_idle_backtest_sweep"):
                        bt_res = await self.orchestrator.run_idle_backtest_sweep()
                        if bt_res.get("best_params"):
                            logger.info(
                                "PostMarketScheduler: best thresholds found: %s | mean_R=%.3f (p5=%.3f, p95=%.3f)",
                                bt_res.get("best_params"),
                                bt_res.get("best_mean_r", 0.0),
                                bt_res.get("p5_r", 0.0),
                                bt_res.get("p95_r", 0.0),
                            )
                except Exception as bt_exc:
                    logger.warning("PostMarketScheduler: idle backtesting sweep error: %s", bt_exc)

            # Breather before next off-market sweep (e.g. 60s) or short pause if market opened
            try:
                sleep_duration = 60.0 if not is_market_open(datetime.now(IST)) else 2.0
                await asyncio.sleep(sleep_duration)
            except asyncio.CancelledError:
                logger.info("PostMarketScheduler: sleep cancelled - shutting down")
                break

    def stop(self) -> None:
        """Signal scheduler to stop gracefully."""
        self._running = False
        logger.info("PostMarketScheduler: stop signal received")

    @staticmethod
    def _secs_until_next_trigger() -> float:
        """Calculate seconds from current time until the next 15:30 IST."""
        now = datetime.now(IST)
        target = now.replace(
            hour=MARKET_CLOSE_TIME.hour,
            minute=MARKET_CLOSE_TIME.minute,
            second=0,
            microsecond=0,
        )
        if now >= target:
            target += timedelta(days=1)
        return max(1.0, (target - now).total_seconds())

