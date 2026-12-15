"""
login/token_cron.py — Daily Upstox access token refresh scheduler.

Runs inside the ``upstox-token-refresh`` container as an always-on service.

Flow on each start:
  1. Immediately attempt token refresh (run_login handles the daily flag —
     if already done today, it skips Selenium and returns the cached token).
  2. Write a readiness sentinel to Redis so dependent services know the token
     is available.
  3. Sleep until 08:30 IST the next calendar day, then repeat.

This means:
  - On fresh daily startup the token is generated before macros-core or
    macros-exec start accepting orders (they depend_on this service being
    service_healthy).
  - If the container is restarted mid-day the flag/Redis cache is respected
    and no duplicate Selenium login is performed.
  - Every morning the new token is generated automatically.

Usage (via docker-compose command override):
    command: ["python", "-m", "login.token_cron"]

Usage (force immediate run, ignoring daily flag — for testing):
    docker compose run --rm upstox-token-refresh python -m login.token_cron --force
"""

from __future__ import annotations

import logging
import sys
import time
from datetime import datetime, timedelta, timezone

log = logging.getLogger("token-cron")
logging.basicConfig(
    level=logging.INFO,
    format='{"ts": "%(asctime)s", "lvl": "%(levelname)s", "svc": "token-cron", "msg": "%(message)s"}',
    datefmt="%Y-%m-%d %H:%M:%S",
)

IST = timezone(timedelta(hours=5, minutes=30))

# Redis key written when this service has a valid token ready.
# Other services can wait on this key before accepting orders.
READY_KEY = "upstox:token_cron_ready"

# Target time for daily re-login (08:30 IST — before market open at 09:15)
TARGET_HOUR = 8
TARGET_MINUTE = 30


# ── helpers ──────────────────────────────────────────────────────────────────

def _next_0830_ist() -> datetime:
    """Return the next 08:30 IST that is strictly in the future."""
    now = datetime.now(IST)
    today_target = now.replace(
        hour=TARGET_HOUR, minute=TARGET_MINUTE, second=0, microsecond=0
    )
    if now < today_target:
        return today_target
    # Already past 08:30 today — aim for tomorrow
    return today_target + timedelta(days=1)


def _sleep_until(target: datetime) -> None:
    """Sleep in 60-second chunks, logging every hour so the container looks alive."""
    last_log = 0.0
    while True:
        remaining = (target - datetime.now(IST)).total_seconds()
        if remaining <= 0:
            break
        # Log progress hourly
        if time.monotonic() - last_log >= 3600:
            log.info(
                "Next token refresh at %s IST (%.1f h away)",
                target.strftime("%Y-%m-%d %H:%M"),
                remaining / 3600,
            )
            last_log = time.monotonic()
        time.sleep(min(60, max(1, remaining)))


def _mark_ready(r) -> None:  # type: ignore[no-untyped-def]
    """Write readiness sentinel to Redis (TTL = end of day)."""
    from login.upstox_login import calculate_eod_ttl_seconds  # noqa: PLC0415

    ttl = calculate_eod_ttl_seconds()
    r.setex(READY_KEY, ttl, "1")
    log.info("Readiness sentinel written to Redis (key=%s, TTL=%ds)", READY_KEY, ttl)


def _ensure_state_dir() -> None:
    """Ensure LOGIN_STATE_DIR exists (named volume may be empty on first run)."""
    import os  # noqa: PLC0415
    state_dir = os.environ.get("LOGIN_STATE_DIR")
    if state_dir:
        import pathlib  # noqa: PLC0415
        pathlib.Path(state_dir).mkdir(parents=True, exist_ok=True)


def _run_refresh(force: bool = False) -> bool:
    """
    Execute daily login flow. Returns True on success, False on failure.
    ``force`` clears the daily flag so Selenium always fires.
    """
    from login.upstox_login import (  # noqa: PLC0415
        FLAG_FILE_PATH,
        get_redis_client,
        run_login,
    )

    if force:
        try:
            FLAG_FILE_PATH.unlink(missing_ok=True)
            log.info("--force: cleared daily flag file for fresh login.")
        except Exception as exc:
            log.warning("Could not clear flag file: %s", exc)

    r = get_redis_client()
    try:
        token = run_login(paper_mode_fallback=True)
        if token:
            _mark_ready(r)
            log.info("Token refresh succeeded.")
            return True
        log.error("run_login returned empty token.")
        return False
    except Exception as exc:
        log.error("Token refresh failed: %s", exc, exc_info=True)
        return False


# ── health-check helper (called by Docker HEALTHCHECK) ───────────────────────

def _check_health() -> None:
    """
    Exit 0 if Redis has the ready sentinel, else exit 1.
    Called by Docker healthcheck:
        CMD ["python", "-m", "login.token_cron", "--health"]
    """
    from login.upstox_login import get_redis_client  # noqa: PLC0415

    try:
        r = get_redis_client()
        val = r.get(READY_KEY)
        if val:
            sys.exit(0)
        sys.exit(1)
    except Exception:
        sys.exit(1)


# ── main loop ────────────────────────────────────────────────────────────────

def main() -> None:
    args = set(sys.argv[1:])

    if "--health" in args:
        _check_health()
        return  # unreachable

    force = "--force" in args
    from config import validate_required_startup_env
    validate_required_startup_env()
    log.info("token-cron starting. force=%s", force)

    _ensure_state_dir()

    # ── First run: refresh immediately (respects daily flag unless --force) ──
    _run_refresh(force=force)

    # ── Loop: sleep until next 08:30 IST, then refresh again ─────────────────
    while True:
        target = _next_0830_ist()
        _sleep_until(target)
        log.info("Daily alarm fired, refreshing token...")
        _run_refresh(force=False)
        time.sleep(90)  # guard against immediate re-trigger


if __name__ == "__main__":
    main()

