"""
login/ip_cron.py — Weekly Monday IP updater scheduler.

Runs inside the ``upstox-ip-cron`` container as an always-on service.
On startup it sleeps until the next Monday 08:30 IST, runs the IP updater
(with --force), then repeats every week.

Usage (via docker-compose):
    command: ["python", "-m", "login.ip_cron"]

Usage (manual test — fires immediately):
    python -m login.ip_cron --now
"""

import sys
import time
import logging
from datetime import datetime, timedelta, timezone

log = logging.getLogger("ip-cron")
logging.basicConfig(
    level=logging.INFO,
    format='{"ts": "%(asctime)s", "lvl": "%(levelname)s", "svc": "ip-cron", "msg": "%(message)s"}',
    datefmt="%Y-%m-%d %H:%M:%S",
)

IST = timezone(timedelta(hours=5, minutes=30))

TARGET_HOUR = 8
TARGET_MINUTE = 30


def _next_monday_ist() -> datetime:
    """Return the next Monday 08:30 IST from now (never in the past)."""
    now = datetime.now(IST)
    # weekday(): Monday=0, Sunday=6
    days_ahead = (0 - now.weekday()) % 7
    if days_ahead == 0:
        # It is Monday — check if we're already past 08:30
        cutoff = now.replace(hour=TARGET_HOUR, minute=TARGET_MINUTE, second=0, microsecond=0)
        if now >= cutoff:
            days_ahead = 7  # already fired this Monday, wait for next
    target = (now + timedelta(days=days_ahead)).replace(
        hour=TARGET_HOUR, minute=TARGET_MINUTE, second=0, microsecond=0
    )
    return target


def _wait_until(target: datetime) -> None:
    """Sleep in short chunks so logs stay alive and SIGTERM is handled."""
    while True:
        now = datetime.now(IST)
        remaining = (target - now).total_seconds()
        if remaining <= 0:
            break
        # Log progress every hour, then sleep at most 60 s at a time
        if remaining > 3600:
            log.info(
                "Next IP update: %s IST (%.1f h away)",
                target.strftime("%Y-%m-%d %H:%M"),
                remaining / 3600,
            )
            time.sleep(3600)
        elif remaining > 60:
            time.sleep(60)
        else:
            time.sleep(max(1, remaining))


def run_once(force: bool = True) -> None:
    """Delegate to the actual IP updater (which handles Selenium login)."""
    log.info("Triggering IP update (force=%s)", force)
    try:
        from login.upstox_ip_updater import run_standalone_ip_update  # noqa: PLC0415

        run_standalone_ip_update(force=force)
        log.info("IP update completed successfully.")
    except Exception as exc:  # noqa: BLE001
        log.error("IP update failed: %s", exc, exc_info=True)


def main() -> None:
    fire_now = "--now" in sys.argv
    from config import validate_required_startup_env
    validate_required_startup_env()
    log.info("ip-cron starting. fire_now=%s", fire_now)

    if fire_now:
        run_once(force=True)
        return

    while True:
        target = _next_monday_ist()
        log.info(
            "Scheduled next run: %s IST (%.1f h away)",
            target.strftime("%Y-%m-%d %H:%M"),
            (target - datetime.now(IST)).total_seconds() / 3600,
        )
        _wait_until(target)
        run_once(force=True)
        # Guard against immediate re-trigger if the update finishes very quickly
        time.sleep(90)


if __name__ == "__main__":
    main()

