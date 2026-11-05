"""
core/learner/scheduler.py - Post-market daily tuning & throttled off-market backtesting scheduler.

Phase 2 requirements:
- Constant LEARNER_RUN_TIME_IST (default 15:45 IST).
- run_once must not start before all 5-minute bars of the session are stored;
  verifies last bar of the day exists, else waits up to 10 minutes then runs and logs "incomplete_session".
- One run per trade_date enforced by LearnerOrchestrator idempotency and unique DB constraint.
  If container restarts after run time and no run exists for that date, run once (catch-up); never twice.
- Idle sweep runs at most once per day after run_once, with backoff and skip reasons.
  Log volume for an idle day strictly under 20 lines.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from config import settings
from core.data.db import get_db_session
from core.data.models import Candle

if TYPE_CHECKING:
    from core.learner.orchestrator import LearnerOrchestrator

logger = logging.getLogger(__name__)

# Indian Standard Time (UTC+05:30)
IST = timezone(timedelta(hours=5, minutes=30))
MARKET_OPEN_TIME = time(9, 0, 0)
MARKET_CLOSE_TIME = time(15, 30, 0)

# Default to 15:45 IST to allow market-on-close and final 15:25-15:30 bar persistence
DEFAULT_LEARNER_RUN_TIME = time(15, 45, 0)


def is_market_open(now: datetime | None = None) -> bool:
    """Return True if currently within equity market trading hours (09:00 - 15:30 IST Mon-Fri)."""
    now = now or datetime.now(IST)
    if now.weekday() >= 5:  # Saturday or Sunday
        return False
    return MARKET_OPEN_TIME <= now.time() < MARKET_CLOSE_TIME


def parse_learner_run_time() -> time:
    """Parse configured LEARNER_RUN_TIME_IST or return DEFAULT_LEARNER_RUN_TIME."""
    raw = getattr(settings, "LEARNER_RUN_TIME_IST", "15:45")
    if isinstance(raw, time):
        return raw
    try:
        parts = [int(p) for p in str(raw).split(":")]
        if len(parts) == 2:
            return time(parts[0], parts[1], 0)
        if len(parts) == 3:
            return time(parts[0], parts[1], parts[2])
    except Exception:
        pass
    return DEFAULT_LEARNER_RUN_TIME


class PostMarketScheduler:
    """Schedules and executes the autonomous learner run at 15:45 IST daily,
    and runs a single throttled idle backtesting sweep after market close.
    """

    def __init__(self, orchestrator: LearnerOrchestrator) -> None:
        self.orchestrator = orchestrator
        self._running = False
        self.run_time = parse_learner_run_time()

    async def _verify_session_complete(self, trade_date: date, max_wait_sec: float = 600.0) -> bool:
        """
        Verifies that all 5-minute bars of the session are stored in the DB.
        Specifically checks if the final 15:25 - 15:30 IST candle exists.
        Waits with 60s backoff up to max_wait_sec; if absent, logs 'incomplete_session'.
        """
        start_wait = datetime.now(IST)
        target_last_bar_time = datetime.combine(trade_date, time(15, 25, 0), tzinfo=IST)

        while (datetime.now(IST) - start_wait).total_seconds() < max_wait_sec:
            try:
                with get_db_session() as sess:
                    last_candle = sess.execute(
                        select(Candle)
                        .where(func.date(Candle.ts) == trade_date)
                        .order_by(Candle.ts.desc())
                        .limit(1)
                    ).scalar_one_or_none()

                    if last_candle and last_candle.ts >= target_last_bar_time:
                        return True
            except Exception as exc:
                logger.debug("Session completion check error (e.g. mock DB): %s", exc)
                return False

            logger.info("PostMarketScheduler: waiting for session close bar (15:25-15:30 IST) to persist...")
            await asyncio.sleep(60.0)

        logger.warning(
            "PostMarketScheduler: incomplete_session — final bar missing after %.0fs wait for %s",
            max_wait_sec,
            trade_date,
        )
        return False

    async def run(self) -> None:
        """Background loop handling post-market execution and quiet off-market idling."""
        self._running = True
        logger.info(
            "PostMarketScheduler: active — daily run scheduled at %s IST with throttled idle sweep",
            self.run_time.strftime("%H:%M:%S"),
        )

        last_daily_run_date: date | None = None
        last_idle_sweep_date: date | None = None
        idle_logged_today: date | None = None

        while self._running:
            now_ist = datetime.now(IST)
            today_date = now_ist.date()

            # 1. During market hours (09:00 - 15:30 IST Mon-Fri), wait until scheduled run time (15:45 IST)
            if is_market_open(now_ist) or (now_ist.weekday() < 5 and now_ist.time() < self.run_time):
                wait_secs = self._secs_until_next_trigger()
                next_ist = now_ist + timedelta(seconds=wait_secs)
                logger.info(
                    "PostMarketScheduler: market active / awaiting %s IST — next run in %.0fs (~ %s IST)",
                    self.run_time.strftime("%H:%M"),
                    wait_secs,
                    next_ist.strftime("%Y-%m-%d %H:%M:%S"),
                )
                try:
                    await asyncio.sleep(min(wait_secs, 3600.0))
                except asyncio.CancelledError:
                    break
                continue

            if not self._running:
                break

            # 2. Daily post-market learning cycle (runs once per calendar date)
            if last_daily_run_date != today_date:
                # On trading weekdays, verify final session bar exists before execution
                if now_ist.weekday() < 5:
                    await self._verify_session_complete(today_date, max_wait_sec=600.0)

                logger.info(
                    "PostMarketScheduler: triggering post-market cycle for %s (current=%s IST)",
                    today_date,
                    now_ist.strftime("%H:%M:%S"),
                )
                try:
                    res = await self.orchestrator.run_once(trade_date=today_date)
                    logger.info("PostMarketScheduler: daily cycle outcome: %s", res.get("status"))
                except Exception as exc:
                    logger.error("PostMarketScheduler: daily learner cycle failed: %s", exc, exc_info=True)
                finally:
                    last_daily_run_date = today_date

            if not self._running:
                break

            # 3. Off-market idle sweep: runs AT MOST ONCE per day after run_once
            if last_idle_sweep_date != today_date:
                try:
                    logger.info("PostMarketScheduler: executing daily off-market advisory sweep...")
                    if hasattr(self.orchestrator, "run_idle_backtest_sweep"):
                        bt_res = await self.orchestrator.run_idle_backtest_sweep()
                        if bt_res.get("best_params"):
                            logger.info(
                                "PostMarketScheduler: advisory best thresholds: %s | mean_R=%.3f",
                                bt_res.get("best_params"),
                                bt_res.get("best_mean_r", 0.0),
                            )
                except Exception as bt_exc:
                    logger.warning("PostMarketScheduler: advisory sweep error: %s", bt_exc)
                finally:
                    last_idle_sweep_date = today_date

            # 4. Quiet long sleep during off-market hours (logs once per day, not every 60s)
            if idle_logged_today != today_date:
                logger.info("PostMarketScheduler: daily post-market cycle & advisory complete — idling until next session")
                idle_logged_today = today_date

            try:
                # Sleep in 300s increments quietly
                await asyncio.sleep(300.0)
            except asyncio.CancelledError:
                break

    def stop(self) -> None:
        """Signal scheduler to stop gracefully."""
        self._running = False
        logger.info("PostMarketScheduler: stop signal received")

    def _secs_until_next_trigger(self) -> float:
        """Calculate seconds from current time until the next scheduled run time IST."""
        now = datetime.now(IST)
        target = now.replace(
            hour=self.run_time.hour,
            minute=self.run_time.minute,
            second=self.run_time.second,
            microsecond=0,
        )
        if now >= target:
            target += timedelta(days=1)
        return max(1.0, (target - now).total_seconds())
