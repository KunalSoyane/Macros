"""exec/health.py — health check for docker compose HEALTHCHECK.

Fails (exit 1) if:
1. DB is unreachable
2. Redis is unreachable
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
        sys.stderr.write(f"Exec health check DB failure: {exc}\n")
        sys.exit(1)

    try:
        from login.upstox_login import get_redis_client

        r = get_redis_client()
        if r is None or not r.ping():
            sys.stderr.write("Exec health check Redis ping failed\n")
            sys.exit(1)
    except Exception as exc:
        sys.stderr.write(f"Exec health check Redis failure: {exc}\n")
        sys.exit(1)

    sys.exit(0)


if __name__ == "__main__":
    main()
