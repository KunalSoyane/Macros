"""
core/learner/health.py — Health check for docker compose HEALTHCHECK.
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
        # If DB connection fails, return 1
        sys.stderr.write(f"Learner health check DB failure: {exc}\n")
        sys.exit(1)
        return

    sys.exit(0)


if __name__ == "__main__":
    main()
