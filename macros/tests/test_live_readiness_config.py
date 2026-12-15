"""
tests/test_live_readiness_config.py — Unit tests for live-trading safety gates in config.py.
"""

from __future__ import annotations

import os
from unittest.mock import patch
import pytest
from pydantic import ValidationError

from config import Settings


def test_live_blocked_when_unarmed(minimal_env):
    """Ensure MACROS_ENV=live raises ValidationError when LIVE_TRADING_ARMED=False."""
    with patch.dict(os.environ, {"MACROS_ENV": "live", "LIVE_TRADING_ARMED": "false"}):
        with pytest.raises(ValidationError) as exc_info:
            Settings(_env_file=None)
        assert "LIVE_TRADING_ARMED=true" in str(exc_info.value)


def test_live_allowed_when_armed(minimal_env):
    """Ensure MACROS_ENV=live succeeds when LIVE_TRADING_ARMED=True."""
    with patch.dict(os.environ, {"MACROS_ENV": "live", "LIVE_TRADING_ARMED": "true"}):
        s = Settings(_env_file=None)
        assert s.MACROS_ENV == "live"
        assert s.LIVE_TRADING_ARMED is True
        assert s.is_live() is True
        assert s.is_paper() is False
        assert s.is_dev() is False


def test_paper_mode_unaffected(minimal_env):
    """Ensure MACROS_ENV=paper succeeds regardless of LIVE_TRADING_ARMED."""
    with patch.dict(os.environ, {"MACROS_ENV": "paper", "LIVE_TRADING_ARMED": "false"}):
        s = Settings(_env_file=None)
        assert s.MACROS_ENV == "paper"
        assert s.is_paper() is True
        assert s.is_live() is False


def test_upstox_order_defaults(minimal_env):
    """Ensure default settings for live Upstox orders."""
    with patch.dict(os.environ, {"MACROS_ENV": "paper"}):
        s = Settings(_env_file=None)
        assert s.UPSTOX_ORDER_TYPE == "LIMIT"
        assert s.UPSTOX_POLL_TIMEOUT_SEC == 10.0

