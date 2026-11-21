"""
macros/scripts/exec_watchdog.py — Watchdog check for macros-exec position monitor heartbeat.

Checks Redis key 'macros:heartbeat:exec'.
If timestamp is missing or age > 120s:
  - Dispatches emergency alert
  - Returns exit code 1 (unhealthy)
Else:
  - Returns exit code 0 (healthy)
"""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from login.upstox_login import get_redis_client
from core.alerts.discord import DiscordAlerter


def check_exec_heartbeat(redis_client=None, alerter=None, max_age_sec: int = 120) -> tuple[bool, str]:
    r = redis_client or get_redis_client()
    alt = alerter or DiscordAlerter()

    if not r:
        msg = "Redis connection failed; cannot verify macros-exec heartbeat."
        try:
            alt.send_alert(
                title="🚨 CRITICAL: macros-exec Watchdog Failure",
                description=msg,
                color=0xE74C3C,
            )
        except Exception:
            pass
        return False, msg

    raw_ts = r.get("macros:heartbeat:exec")
    if not raw_ts:
        msg = "No heartbeat found in Redis ('macros:heartbeat:exec'). macros-exec may not be running!"
        try:
            alt.send_alert(
                title="🚨 CRITICAL: macros-exec Heartbeat Lost",
                description=f"{msg}\nOpen positions are unmonitored!",
                color=0xE74C3C,
            )
        except Exception:
            pass
        return False, msg

    try:
        ts_val = float(raw_ts.decode("utf-8") if isinstance(raw_ts, bytes) else raw_ts)
    except Exception:
        ts_val = 0.0

    age = time.time() - ts_val
    if age > max_age_sec:
        msg = f"macros-exec heartbeat is stale! Last heartbeat was {age:.1f}s ago (threshold {max_age_sec}s)."
        try:
            alt.send_alert(
                title="🚨 CRITICAL: macros-exec Heartbeat Stale",
                description=f"{msg}\nPositions unmonitored for >{max_age_sec}s! Immediate intervention required.",
                color=0xE74C3C,
            )
        except Exception:
            pass
        return False, msg

    return True, f"Heartbeat OK (age: {age:.1f}s)"


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Watchdog for macros-exec heartbeat")
    parser.add_argument("--loop", action="store_true", help="Run continuously in a loop")
    parser.add_argument("--interval", type=int, default=30, help="Check interval in seconds")
    parser.add_argument("--max-age", type=int, default=120, help="Heartbeat max age in seconds")
    args = parser.parse_args()

    if args.loop:
        print(f"Starting macros-exec watchdog daemon (interval={args.interval}s, max_age={args.max_age}s)...")
        while True:
            healthy, status_msg = check_exec_heartbeat(max_age_sec=args.max_age)
            print(f"[{'HEALTHY' if healthy else 'CRITICAL'}] {status_msg}")
            time.sleep(args.interval)
    else:
        healthy, status_msg = check_exec_heartbeat(max_age_sec=args.max_age)
        print(f"[{'HEALTHY' if healthy else 'CRITICAL'}] {status_msg}")
        sys.exit(0 if healthy else 1)
