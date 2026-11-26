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

from config import log_startup_config, settings, validate_required_startup_env
from core.data.db import get_db_session
from core.engine import TradingEngine
from login.upstox_login import get_redis_client
from utils.logging_filter import configure_logging_redaction
import httpx

logger = logging.getLogger(__name__)


async def main() -> None:
    configure_logging_redaction(service_name="core")
    validate_required_startup_env()

    logger.info("macros-core starting")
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
            if freeze_state.get("macros:freeze:ip_mismatch"):
                if getattr(settings, "MACROS_ENV", "paper") == "paper":
                    logger.warning(
                        "WARNING: IP mismatch freeze active (%s) in paper mode — proceeding without blocking paper cycle.",
                        freeze_state["macros:freeze:ip_mismatch"],
                    )
    except Exception as fz_err:
        logger.debug("Could not log startup freeze state: %s", fz_err)

    if settings.MACROS_ENV == "live" or settings.LIVE_TRADING_ARMED:
        reasons: list[str] = []
        if not settings.LIVE_TRADING_ARMED:
            reasons.append("LIVE_TRADING_ARMED is false")
        if not getattr(settings, "LIVE_PHASE_L_CONFIRMED", False):
            reasons.append("LIVE_PHASE_L_CONFIRMED is false")

        # Preflight checks: DB, Redis, Risk Guard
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
                # Check IP mismatch and active kill switches
                ip_freeze = r.get("macros:freeze:ip_mismatch")
                if ip_freeze:
                    if isinstance(ip_freeze, bytes):
                        ip_freeze = ip_freeze.decode("utf-8", errors="replace")
                    if getattr(settings, "MACROS_ENV", "paper") == "paper":
                        logger.warning(
                            "WARNING: IP mismatch freeze active (%s) in paper mode — proceeding without blocking paper cycle.",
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

        try:
            rg_resp = httpx.get(f"{settings.RISK_GUARD_URL}/health", timeout=3.0)
            if rg_resp.status_code != 200:
                reasons.append(f"Risk Guard unhealthy (HTTP {rg_resp.status_code})")
        except Exception as rg_exc:
            reasons.append(f"Risk Guard unreachable: {rg_exc}")

        if reasons:
            logger.critical("STARTUP REFUSED (LIVE_TRADING_ARMED=%s): %s", settings.LIVE_TRADING_ARMED, "; ".join(reasons))
            sys.exit(1)

        logger.warning("⚠️ LIVE TRADING MODE IS ACTIVE — REAL ORDERS WILL BE ROUTED TO UPSTOX ⚠️")

    logger.info("macros-core active — launching autonomous TradingEngine")

    try:
        engine = TradingEngine()
    except Exception as exc:
        logger.error("Failed to initialize TradingEngine: %s", exc)
        engine = None

    # Note: Learner is now decoupled into standalone macros-learner container.
    cycle_interval = max(30, int(settings.CYCLE_SECONDS))

    is_cycle_running = False

    from core.learner.scheduler import IST, is_market_open
    import time

    while True:
        cycle_start = asyncio.get_running_loop().time()
        now_ist = datetime.now(IST)
        market_open = is_market_open(now_ist)

        if not market_open:
            logger.info(
                "Market closed (outside 09:00 - 15:30 IST, current=%s IST) — TradingEngine idling until 09:00 IST open. Self-learning and backtesting active in background.",
                now_ist.strftime("%H:%M:%S"),
            )
        elif engine is not None:
            if is_cycle_running:
                logger.warning("Previous cycle still running — skipping this 5m cycle tick (P6)")
            else:
                cycle_budget = float(getattr(settings, "CYCLE_SECONDS", 300.0))
                try:
                    is_cycle_running = True
                    # Run sync engine cycle in worker thread with timeout budget matching cycle interval
                    summary = await asyncio.wait_for(
                        asyncio.to_thread(engine.run_cycle),
                        timeout=cycle_budget,
                    )
                    logger.info("Cycle completed successfully: %s", summary)
                    try:
                        if engine.r:
                            engine.r.set("macros:health:core:consecutive_failures", "0")
                            engine.r.set("macros:health:core:last_cycle_ts", str(int(time.time())))
                    except Exception:
                        pass
                except TimeoutError:
                    try:
                        if engine.r:
                            engine.r.incr("macros:health:core:consecutive_failures")
                    except Exception:
                        pass
                    logger.error(
                        "Decision cycle timed out (exceeded %ds budget) — skipped remainder.",
                        int(cycle_budget),
                    )
                except Exception as exc:
                    try:
                        if engine.r:
                            engine.r.incr("macros:health:core:consecutive_failures")
                    except Exception:
                        pass
                    logger.error("Decision cycle failed with error: %s", exc, exc_info=True)
                finally:
                    is_cycle_running = False

        elapsed = asyncio.get_running_loop().time() - cycle_start
        sleep_secs = max(5.0, cycle_interval - elapsed)
        await asyncio.sleep(sleep_secs)


if __name__ == "__main__":
    asyncio.run(main())
