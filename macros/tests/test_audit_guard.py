"""
tests/test_audit_guard.py — Tests for production database and Redis isolation guard.
"""

from __future__ import annotations

import os
import sys
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.data.audit_guard import (
    enforce_test_environment,
    parse_db_name,
    parse_redis_db,
    ProdEnvironmentGuardError,
)


def test_parse_db_name():
    assert parse_db_name("postgresql+psycopg://user:pass@localhost:5432/macros") == "macros"
    assert parse_db_name("postgresql://user:pass@localhost:5432/macros_test?sslmode=disable") == "macros_test"
    assert parse_db_name("postgresql://postgres:5432/macros_scratch") == "macros_scratch"


def test_parse_redis_db():
    assert parse_redis_db(0) == 0
    assert parse_redis_db("0") == 0
    assert parse_redis_db("redis://localhost:6379/0") == 0
    assert parse_redis_db("redis://localhost:6379/1") == 1
    assert parse_redis_db(15) == 15


def test_guard_refuses_prod_database():
    """Guard must refuse connection to production database 'macros'."""
    with pytest.raises(ProdEnvironmentGuardError, match="production database 'macros'"):
        enforce_test_environment(
            custom_db_url="postgresql+psycopg://user:pass@localhost:5432/macros",
            custom_redis_url="redis://localhost:6379/1",
        )


def test_guard_refuses_non_test_database():
    """Guard must refuse connection to any database not containing 'test' or 'scratch'."""
    with pytest.raises(ProdEnvironmentGuardError, match="does not contain 'test' or 'scratch'"):
        enforce_test_environment(
            custom_db_url="postgresql+psycopg://user:pass@localhost:5432/production_live",
            custom_redis_url="redis://localhost:6379/1",
        )


def test_guard_refuses_prod_redis():
    """Guard must refuse connection to production Redis DB 0."""
    with pytest.raises(ProdEnvironmentGuardError, match="production Redis db 0"):
        enforce_test_environment(
            custom_db_url="postgresql+psycopg://user:pass@localhost:5432/macros_test",
            custom_redis_url="redis://localhost:6379/0",
        )


def test_guard_accepts_test_db_and_test_redis():
    """Guard succeeds when given isolated test database and test Redis db."""
    info = enforce_test_environment(
        custom_db_url="postgresql+psycopg://user:pass@localhost:5432/macros_test",
        custom_redis_url="redis://localhost:6379/1",
    )
    assert info["db_name"] == "macros_test"
    assert info["redis_db"] == 1
