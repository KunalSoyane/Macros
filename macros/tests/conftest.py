"""tests/conftest.py — shared pytest fixtures for all phases."""

from __future__ import annotations

import os

# Set safe test defaults before settings singleton is imported during test collection
os.environ["LIVE_TRADING_ARMED"] = "true"
os.environ["MACROS_ENV"] = "paper"
# Production uses 0.05% slippage as configured in .env (COINDCX_SLIPPAGE_PCT=0.05 fallback in shrink.py)
os.environ["COINDCX_SLIPPAGE_PCT"] = "0.05"
os.environ["ACTIVE_QUOTE_MAX_AGE_SEC"] = "60"
os.environ["SANITY_MAX_DEVIATION_PCT"] = "3.0"
os.environ["ENTRY_CUTOFF_IST"] = "15:00"
os.environ["INTRADAY_SQUAREOFF_IST"] = "15:20"
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://macros:test@localhost:5432/macros_test")
os.environ.setdefault("POSTGRES_PASSWORD", "test_pg_password")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/1")
os.environ.setdefault("REDIS_PASSWORD", "test_redis_password")
os.environ.setdefault("START_CAPITAL_INR", "10000.0")
os.environ.setdefault("DAILY_LOSS_LIMIT_INR", "1000.0")
os.environ.setdefault("EQUITY_FLOOR_INR", "8000.0")

import pytest


@pytest.fixture(autouse=True)
def set_paper_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure tests always run against paper env, matching production settings."""
    monkeypatch.setenv("MACROS_ENV", "paper")
    monkeypatch.setenv("COINDCX_SLIPPAGE_PCT", "0.05")
    monkeypatch.setenv("ACTIVE_QUOTE_MAX_AGE_SEC", "60")
    monkeypatch.setenv("SANITY_MAX_DEVIATION_PCT", "3.0")
    monkeypatch.setenv("ENTRY_CUTOFF_IST", "15:00")
    monkeypatch.setenv("INTRADAY_SQUAREOFF_IST", "15:20")
    for k, v in (
        ("DATABASE_URL", "postgresql+psycopg://macros:test@localhost:5432/macros_test"),
        ("POSTGRES_PASSWORD", "test_pg_password"),
        ("REDIS_URL", "redis://localhost:6379/1"),
        ("REDIS_PASSWORD", "test_redis_password"),
        ("START_CAPITAL_INR", "10000.0"),
        ("DAILY_LOSS_LIMIT_INR", "1000.0"),
        ("EQUITY_FLOOR_INR", "8000.0"),
    ):
        if not os.environ.get(k):
            monkeypatch.setenv(k, v)
    from config import settings
    if not settings.RISK_SIGNING_KEY.get_secret_value():
        monkeypatch.setattr(settings.RISK_SIGNING_KEY, "get_secret_value", lambda: "a" * 64)


@pytest.fixture
def minimal_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Set the minimal required env vars so Settings() can be constructed
    in tests without a real .env file.
    """
    env_vars = {
        "MACROS_ENV": "paper",
        "DATABASE_URL": "postgresql+psycopg://macros:test@localhost:5432/macros_test",
        "POSTGRES_PASSWORD": "test_pg_password",
        "REDIS_URL": "redis://localhost:6379/0",
        "REDIS_PASSWORD": "test_redis_password",
        "UPSTOX_API_KEY": "test_upstox_key",
        "UPSTOX_SECRET": "test_upstox_secret",
        "UPSTOX_MOBILE": "9999999999",
        "UPSTOX_PIN": "123456",
        "UPSTOX_TOTP_SECRET": "JBSWY3DPEHPK3PXP",
        "UPSTOX_WHITELISTED_IP": "1.2.3.4",
        "COINDCX_API_KEY": "test_coindcx_key",
        "COINDCX_API_SECRET": "test_coindcx_secret",
        "DISCORD_WEBHOOK_URL": "https://discord.com/api/webhooks/test",
        "DISCORD_BOT_TOKEN": "test_discord_token",
        "DISCORD_OWNER_ID": "123456789",
        "GEMINI_API_KEY": "test_gemini_key",
        "GROQ_API_KEY": "test_groq_key",
        "OPENROUTER_API_KEY": "test_openrouter_key",
        "FREELLM_API_KEY": "test_freellm_key",
        "FREELLM_BASE_URL": "http://127.0.0.1:3001/v1",
        "FREELLM_MODEL": "auto",
        "DASHBOARD_PASSWORD_HASH": "$argon2id$v=19$m=65536,t=3,p=4$test",
        "SESSION_SECRET": "super_secret_session_key_for_tests_32chars",
        "RISK_SIGNING_KEY": "a" * 64,  # 256-bit hex
        "INTRADAY_ENABLED": "true",
        "MULTIDAY_ENABLED": "false",
        "CRYPTO_ENABLED": "false",
    }
    for key, value in env_vars.items():
        monkeypatch.setenv(key, value)


import functools
import redis
from sqlalchemy import create_engine, text


@functools.lru_cache(maxsize=1)
def is_postgres_available() -> bool:
    try:
        from core.data.db import get_database_url
        url = get_database_url()
        engine = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 1})
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@functools.lru_cache(maxsize=1)
def is_redis_available() -> bool:
    try:
        from config import settings
        url = settings.REDIS_URL.get_secret_value() or "redis://redis:6379/0"
        r = redis.from_url(url, socket_timeout=1, socket_connect_timeout=1)
        r.ping()
        return True
    except Exception:
        return False


@pytest.fixture
def require_postgres() -> None:
    """Skip test if PostgreSQL is not available in the current environment."""
    if not is_postgres_available():
        pytest.skip("PostgreSQL database unavailable in current environment")


@pytest.fixture
def require_redis() -> None:
    """Skip test if Redis is not available in the current environment."""
    if not is_redis_available():
        pytest.skip("Redis service unavailable in current environment")


@pytest.fixture(autouse=True)
def clean_test_db_and_redis() -> None:
    """C7: Per-test hermetic cleanup of macros_test trade/state tables and Redis db 1 (never touches prod or candles)."""
    if is_postgres_available():
        try:
            from core.data.db import get_database_url
            url = get_database_url()
            if url.rsplit("/", 1)[-1].split("?")[0] == "macros_test":
                eng = create_engine(url, pool_pre_ping=True, connect_args={"connect_timeout": 1})
                with eng.begin() as conn:
                    tbls = [
                        r[0]
                        for r in conn.execute(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname='public' "
                                "AND tablename NOT IN ('candles', 'instruments', 'alembic_version', 'audit_log', 'strategy_parameters')"
                            )
                        ).fetchall()
                    ]
                    if tbls:
                        quoted = ", ".join(f'"{t}"' for t in tbls)
                        conn.execute(text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"))
        except Exception:
            pass
    if is_redis_available():
        try:
            url = os.environ.get("REDIS_URL") or ""
            if not url:
                from config import settings
                url = settings.REDIS_URL.get_secret_value() or ""
            if url.rstrip("/").endswith("/1"):
                r = redis.from_url(url, socket_timeout=1, socket_connect_timeout=1)
                r.flushdb()
        except Exception:
            pass


@pytest.fixture
def client_authenticated():
    """Authenticated client for dashboard verification."""
    from fastapi.testclient import TestClient
    from dashboard.app import app
    from dashboard.auth import SESSION_COOKIE_NAME, create_session_token

    client = TestClient(app)
    token = create_session_token("owner")
    client.cookies.set(SESSION_COOKIE_NAME, token)
    return client
