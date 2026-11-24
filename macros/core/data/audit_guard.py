"""
core/data/audit_guard.py — Enforces isolated test database and test Redis DB for audit/replay scripts.

Safety Invariant:
No audit, replay, or benchmark script may EVER execute against the production PostgreSQL
database ('macros') or production Redis db (0).

If a script attempts to connect to production resources, this guard raises RuntimeError
and aborts execution immediately.
"""

from __future__ import annotations

import logging
import os
import sys
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

PROD_DB_NAME = "macros"
PROD_REDIS_DB = 0


class ProdEnvironmentGuardError(RuntimeError):
    """Raised when an audit or replay script attempts to run against production resources."""
    pass


def parse_db_name(url: str) -> str:
    """Extract database name from connection URL."""
    try:
        # Handles postgresql+psycopg://user:pw@host:port/dbname
        cleaned = url.split("?")[0]
        parsed = urlparse(cleaned)
        path = parsed.path.lstrip("/")
        return path
    except Exception:
        return ""


def parse_redis_db(url_or_db: str | int | None) -> int:
    """Extract Redis db index from URL or integer."""
    if url_or_db is None:
        return 0
    if isinstance(url_or_db, int):
        return url_or_db
    try:
        s = str(url_or_db).strip()
        if s.isdigit():
            return int(s)
        parsed = urlparse(s)
        path = parsed.path.lstrip("/")
        return int(path) if path.isdigit() else 0
    except Exception:
        return 0


def enforce_test_environment(custom_db_url: str | None = None, custom_redis_url: str | None = None) -> dict[str, str | int]:
    """
    Ensure the execution environment is strictly isolated to a test database and test Redis db.
    Raises ProdEnvironmentGuardError if target is the production database or Redis DB 0.
    """
    from config import settings

    # 1. Inspect Database URL
    db_url = custom_db_url or os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not db_url:
        # Fall back to settings
        try:
            db_url = settings.DATABASE_URL.get_secret_value()
        except Exception:
            db_url = ""

    db_name = parse_db_name(db_url)

    if db_name.lower() == PROD_DB_NAME.lower():
        err_msg = (
            f"🛑 PRODUCTION GUARD VIOLATION: Audit/replay script attempted to connect to "
            f"production database '{PROD_DB_NAME}'! Refusing to run. "
            f"Audit scripts must point to a dedicated test database (e.g. 'macros_test')."
        )
        logger.error(err_msg)
        raise ProdEnvironmentGuardError(err_msg)

    if not ("test" in db_name.lower() or "scratch" in db_name.lower()):
        err_msg = (
            f"🛑 PRODUCTION GUARD VIOLATION: Database name '{db_name}' does not contain 'test' or 'scratch'. "
            f"Audit scripts require an isolated test database."
        )
        logger.error(err_msg)
        raise ProdEnvironmentGuardError(err_msg)

    # 2. Inspect Redis DB
    redis_url = custom_redis_url or os.environ.get("TEST_REDIS_URL") or os.environ.get("REDIS_URL")
    redis_db_env = os.environ.get("TEST_REDIS_DB") or os.environ.get("REDIS_DB")
    redis_db = parse_redis_db(redis_db_env if redis_db_env is not None else redis_url)

    if redis_db == PROD_REDIS_DB:
        err_msg = (
            f"🛑 PRODUCTION GUARD VIOLATION: Audit/replay script attempted to connect to "
            f"production Redis db {PROD_REDIS_DB}! Refusing to run. "
            f"Audit scripts must use an isolated Redis database (e.g. REDIS_DB=1 or db=15)."
        )
        logger.error(err_msg)
        raise ProdEnvironmentGuardError(err_msg)

    logger.info("🛡️ Audit environment verified: DB='%s', Redis DB=%d", db_name, redis_db)
    return {"db_name": db_name, "redis_db": redis_db, "db_url": db_url}
