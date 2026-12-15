"""
macros/exec/watchdog.py — Watchdog check for macros-exec position monitor heartbeat.

Checks Redis key 'macros:heartbeat:exec'.
Alerting Rules (Phase 4e):
- Heartbeat is monitored continuously.
- Critical alerts are dispatched ONLY if:
    (i) During market hours + 5m grace (Mon-Fri 09:10-15:35 IST), OR
    (ii) When open positions exist in database (Position.is_open == True).
- Alert text mentions "positions unmonitored" ONLY IF open positions > 0.
- Outage alert dedup: At most ONE alert per outage period.
- Recovery alert: When heartbeat restores after an outage, sends a 'RECOVERED' message.
"""

from __future__ import annotations

from datetime import datetime, time as dt_time, timedelta, timezone
import logging
import os
import sys
import time
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import validate_required_startup_env
from core.alerts.discord import DiscordAlerter
from core.data.db import get_db_session
from core.data.models import Position
from login.upstox_login import get_redis_client

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
OUTAGE_FLAG_KEY = "macros:watchdog:exec_outage_active"

# In-memory state for Redis connectivity outage dedup (cannot store in Redis when Redis is down)
_redis_outage_state: dict[str, bool] = {"active": False}


def reset_redis_outage_state() -> None:
    """Reset in-memory Redis outage dedup state (primarily for tests)."""
    _redis_outage_state["active"] = False


def is_market_hours_with_grace(dt: datetime | None = None) -> bool:
    """Return True if current time is within market hours + 5 minutes grace (Mon-Fri 09:10 - 15:35 IST)."""
    now_ist = (dt or datetime.now(timezone.utc)).astimezone(IST)
    if now_ist.weekday() >= 5:  # Saturday or Sunday
        return False
    t = now_ist.time()
    return dt_time(9, 10) <= t <= dt_time(15, 35)


def get_open_positions_count() -> int:
    """Query number of open positions from PostgreSQL database."""
    try:
        with get_db_session() as session:
            return session.query(Position).filter(Position.is_open == True).count()  # noqa: E712
    except Exception as exc:
        logger.warning("Watchdog could not query open positions: %s", exc)
        return 0


def check_exec_heartbeat(
    redis_client: Any = None,
    alerter: Any = None,
    max_age_sec: int = 120,
    open_positions: int | None = None,
    current_time: datetime | None = None,
) -> tuple[bool, str]:
    """
    Check if macros-exec heartbeat is present and fresh.
    Returns (healthy: bool, status_msg: str).
    Never raises on Redis errors; sends ONE deduped alert on Redis failure and a recovery alert when restored.
    """
    alt = alerter or DiscordAlerter()
    now_dt = current_time or datetime.now(timezone.utc)

    try:
        r = redis_client or get_redis_client()
        if not r:
            raise ConnectionError("get_redis_client() returned None")
        r.ping()
        raw_ts = r.get("macros:heartbeat:exec")
        outage_was_active = r.get(OUTAGE_FLAG_KEY) in ("1", b"1")
    except Exception as exc:
        err_msg = f"watchdog cannot read Redis: {exc}"
        logger.error(err_msg)
        if not _redis_outage_state["active"]:
            _redis_outage_state["active"] = True
            try:
                alt.send_alert(
                    title="🚨 CRITICAL: watchdog cannot read Redis",
                    description=err_msg,
                    color=0xE74C3C,
                )
            except Exception as alert_exc:
                logger.warning("Failed to send Redis error alert: %s", alert_exc)
        return False, err_msg

    # Redis read succeeded — if recovering from a Redis outage, send recovery alert
    if _redis_outage_state["active"]:
        _redis_outage_state["active"] = False
        try:
            alt.send_alert(
                title="✅ RECOVERED: watchdog Redis connection restored",
                description="watchdog can read Redis again and resumed monitoring macros-exec heartbeat.",
                color=0x2ECC71,
            )
        except Exception as alert_exc:
            logger.warning("Failed to send Redis recovery alert: %s", alert_exc)

    # Determine whether watchdog should alert
    in_market = is_market_hours_with_grace(now_dt)
    n_open = get_open_positions_count() if open_positions is None else open_positions
    should_alert = in_market or (n_open > 0)

    is_missing = not raw_ts
    age = 0.0

    if not is_missing:
        try:
            ts_val = float(raw_ts.decode("utf-8") if isinstance(raw_ts, bytes) else raw_ts)
            age = time.time() - ts_val
        except Exception:
            age = float("inf")

    is_stale = not is_missing and (age > max_age_sec)
    is_failed = is_missing or is_stale

    if is_failed:
        if is_missing:
            failure_title = "🚨 CRITICAL: macros-exec Heartbeat Lost"
            base_msg = "No heartbeat found in Redis ('macros:heartbeat:exec'). macros-exec may not be running!"
        else:
            failure_title = "🚨 CRITICAL: macros-exec Heartbeat Stale"
            base_msg = f"macros-exec heartbeat is stale! Last heartbeat was {age:.1f}s ago (threshold {max_age_sec}s)."

        # Position monitoring phrasing: ONLY if open positions > 0
        if n_open > 0:
            pos_msg = f"⚠️ {n_open} open position(s) are UNMONITORED! Immediate intervention required."
        else:
            pos_msg = "No open positions currently at risk."

        full_desc = f"{base_msg}\n{pos_msg}"

        if should_alert:
            # Alert Dedup: Send at most one alert per outage
            try:
                if not outage_was_active:
                    alt.send_alert(
                        title=failure_title,
                        description=full_desc,
                        color=0xE74C3C,
                    )
                    r.set(OUTAGE_FLAG_KEY, "1", ex=86400)
            except Exception as exc:
                logger.warning("Failed to send outage alert: %s", exc)
        return False, full_desc

    # Heartbeat is Healthy: Check if recovering from a previous outage
    if outage_was_active:
        try:
            alt.send_alert(
                title="✅ RECOVERED: macros-exec Heartbeat Restored",
                description=f"macros-exec heartbeat is healthy again (age: {age:.1f}s). Position monitoring active.",
                color=0x2ECC71,
            )
            r.delete(OUTAGE_FLAG_KEY)
        except Exception as exc:
            logger.warning("Failed to send recovery alert: %s", exc)

    return True, f"Heartbeat OK (age: {age:.1f}s)"


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Watchdog for macros-exec heartbeat")
    parser.add_argument("--loop", action="store_true", help="Run continuously in a loop")
    parser.add_argument("--interval", type=int, default=30, help="Check interval in seconds")
    parser.add_argument("--max-age", type=int, default=120, help="Heartbeat max age in seconds")
    args = parser.parse_args()

    if args.loop:
        validate_required_startup_env()
        print("validate_required_startup_env OK (watchdog)", flush=True)
        print(f"Starting macros-exec watchdog daemon (interval={args.interval}s, max_age={args.max_age}s)...", flush=True)
        consecutive_errors = 0
        while True:
            try:
                healthy, status_msg = check_exec_heartbeat(max_age_sec=args.max_age)
                print(f"[{'HEALTHY' if healthy else 'CRITICAL'}] {status_msg}", flush=True)
                if "watchdog cannot read Redis" in status_msg:
                    consecutive_errors += 1
                    sleep_sec = min(300, args.interval * (2 ** min(consecutive_errors - 1, 4)))
                else:
                    consecutive_errors = 0
                    sleep_sec = args.interval
            except Exception as exc:
                consecutive_errors += 1
                sleep_sec = min(300, args.interval * (2 ** min(consecutive_errors - 1, 4)))
                print(f"[ERROR] Watchdog loop exception (backing off {sleep_sec}s): {exc}", flush=True)
            time.sleep(sleep_sec)
    else:
        healthy, status_msg = check_exec_heartbeat(max_age_sec=args.max_age)
        print(f"[{'HEALTHY' if healthy else 'CRITICAL'}] {status_msg}", flush=True)
        sys.exit(0 if healthy else 1)


if __name__ == "__main__":
    main()
