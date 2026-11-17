"""core/health.py — health check for docker compose HEALTHCHECK.

Fails (exit 1) if:
1. DB is unreachable
2. Redis is unreachable
3. run_cycle raised in the last 2 consecutive cycles (macros:health:core:consecutive_failures >= 2)
"""

from __future__ import annotations

import sys


def main() -> None:
    try:
        from core.data.db import get_db_session
        from sqlalchemy import text

        with get_db_session() as session:
            session.execute(text("SELECT 1"))
    except Exception as exc:
        sys.stderr.write(f"Core health check DB failure: {exc}\n")
        sys.exit(1)

    try:
        from login.upstox_login import get_redis_client

        r = get_redis_client()
        if r is None or not r.ping():
            sys.stderr.write("Core health check Redis ping failed\n")
            sys.exit(1)

        failures = int(r.get("macros:health:core:consecutive_failures") or 0)
        if failures >= 2:
            sys.stderr.write(
                f"Core health check failed: {failures} consecutive cycle failures\n"
            )
            sys.exit(1)
    except Exception as exc:
        sys.stderr.write(f"Core health check Redis failure: {exc}\n")
        sys.exit(1)

    sys.exit(0)


if __name__ == "__main__":
    main()
