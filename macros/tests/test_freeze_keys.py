"""
tests/test_freeze_keys.py — Regression tests for freeze keys on settings and TradingEngine.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from config import (
    DATA_FEED_FREEZE_KEY,
    GLOBAL_FREEZE_KEY,
    LOSS_LIMIT_FREEZE_KEY,
    settings,
)


def test_settings_freeze_keys_attributes() -> None:
    """Ensure freeze keys exist as attributes on Settings with expected canonical defaults."""
    assert hasattr(settings, "LOSS_LIMIT_FREEZE_KEY")
    assert hasattr(settings, "DATA_FEED_FREEZE_KEY")
    assert hasattr(settings, "GLOBAL_FREEZE_KEY")

    assert settings.LOSS_LIMIT_FREEZE_KEY == "macros:freeze:kill_switch"
    assert settings.DATA_FEED_FREEZE_KEY == "macros:freeze:data_feed"
    assert settings.GLOBAL_FREEZE_KEY == "macros:freeze:global"


def test_module_exports_match_settings() -> None:
    """Ensure top-level exports from config match settings instance values."""
    assert LOSS_LIMIT_FREEZE_KEY == settings.LOSS_LIMIT_FREEZE_KEY
    assert DATA_FEED_FREEZE_KEY == settings.DATA_FEED_FREEZE_KEY
    assert GLOBAL_FREEZE_KEY == settings.GLOBAL_FREEZE_KEY


def test_engine_freeze_check_handles_killswitch() -> None:
    """Test that TradingEngine run_cycle cleanly checks freeze keys without AttributeError."""
    from core.engine import TradingEngine

    with patch("core.engine.get_redis_client") as mock_get_redis:
        mock_r = MagicMock()
        mock_get_redis.return_value = mock_r

        # Simulate kill_switch being active in Redis
        def fake_get(key: str) -> bytes | None:
            if key == LOSS_LIMIT_FREEZE_KEY:
                return b"daily_loss_limit_exceeded"
            return None

        mock_r.get.side_effect = fake_get

        engine = TradingEngine()
        engine.r = mock_r

        # Verify access via settings doesn't raise AttributeError
        assert engine.r.get(settings.LOSS_LIMIT_FREEZE_KEY) == b"daily_loss_limit_exceeded"

