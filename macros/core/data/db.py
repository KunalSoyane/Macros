"""
core/data/db.py — Database engine, session maker, and connection utilities.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
import logging
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from config import settings
from core.data.models import Base

logger = logging.getLogger(__name__)

# Default master/app engine
_default_engine: Engine | None = None
_default_sessionmaker: sessionmaker[Session] | None = None


def get_database_url() -> str:
    """Return the primary database connection URL from settings."""
    url = settings.DATABASE_URL.get_secret_value() if settings.DATABASE_URL else ""
    if not url:
        url = "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros"
    # When running on host outside Docker, map @postgres: to @localhost:
    import os
    if not os.path.exists("/.dockerenv") and "@postgres:" in url:
        url = url.replace("@postgres:", "@localhost:")
    return url


def get_engine(url: str | None = None) -> Engine:
    """Get or create SQLAlchemy engine."""
    global _default_engine, _default_sessionmaker
    if url is not None:
        return create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=10)

    if _default_engine is None:
        db_url = get_database_url()
        _default_engine = create_engine(db_url, pool_pre_ping=True, pool_size=10, max_overflow=20)
        _default_sessionmaker = sessionmaker(bind=_default_engine, expire_on_commit=False)
    return _default_engine


def get_sessionmaker(engine: Engine | None = None) -> sessionmaker[Session]:
    """Get sessionmaker factory."""
    global _default_sessionmaker
    if engine is not None:
        return sessionmaker(bind=engine, expire_on_commit=False)
    if _default_sessionmaker is None:
        get_engine()
    assert _default_sessionmaker is not None
    return _default_sessionmaker


@contextmanager
def get_db_session(engine: Engine | None = None) -> Generator[Session, None, None]:
    """Context manager yielding a transactional database session."""
    sm = get_sessionmaker(engine)
    session: Session = sm()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def create_all_tables(engine: Engine | None = None) -> None:
    """Create all declarative tables if they do not exist."""
    eng = engine or get_engine()
    Base.metadata.create_all(bind=eng)
    logger.info("All metadata tables verified/created.")
    # Idempotent migrations — ADD COLUMN IF NOT EXISTS is a no-op on existing columns.
    _run_migrations(eng)


def _run_migrations(eng: Engine) -> None:
    """Apply incremental schema migrations that cannot be expressed in SQLAlchemy declarative models."""
    from sqlalchemy import text as _text

    migrations = [
        # Phase 10 Kronos: persist ML signal alongside LLM enrichment
        """
        ALTER TABLE proposal_enrichments
            ADD COLUMN IF NOT EXISTS kronos_signal JSONB;
        """,
        # Phase 4b: real opened_at timestamp for Position model
        """
        ALTER TABLE positions
            ADD COLUMN IF NOT EXISTS opened_at TIMESTAMP WITH TIME ZONE DEFAULT now();
        """,
    ]
    with eng.begin() as conn:
        for stmt in migrations:
            try:
                conn.execute(_text(stmt.strip()))
            except Exception as mig_err:
                logger.warning("Migration step skipped (may already exist): %s", mig_err)
