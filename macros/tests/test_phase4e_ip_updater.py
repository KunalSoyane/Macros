"""
tests/test_phase4e_ip_updater.py — Tests for Upstox IP updater and IP guard (Phase 4e).
"""

from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest
from login.ip_guard import check_ip_whitelist, get_effective_whitelisted_ip, IP_FREEZE_REDIS_KEY
from login.upstox_ip_updater import _sync_local_ip_config


def test_sync_local_ip_config_no_frozen_error():
    """Verify _sync_local_ip_config updates Redis and doesn't crash on frozen Settings."""
    mock_redis = MagicMock()
    # Call _sync_local_ip_config with a new IP
    with patch("login.upstox_ip_updater.set_key"):
        _sync_local_ip_config("103.121.240.25", redis_client=mock_redis)

    # Must have stored in Redis
    mock_redis.set.assert_called_with("macros:config:upstox_whitelisted_ip", "103.121.240.25")
    # Must have cleared freeze key
    mock_redis.delete.assert_called_with(IP_FREEZE_REDIS_KEY)


def test_get_effective_whitelisted_ip_reads_redis():
    """Verify get_effective_whitelisted_ip prioritizes Redis value over default settings."""
    mock_redis = MagicMock()
    mock_redis.get.return_value = b"103.121.240.99"
    ip = get_effective_whitelisted_ip(mock_redis)
    assert ip == "103.121.240.99"


def test_ip_guard_live_mode_blocks_on_mismatch():
    """Live mode must block and freeze trading when IP does not match."""
    from config import settings
    mock_redis = MagicMock()
    orig = settings.MACROS_ENV
    try:
        object.__setattr__(settings, "MACROS_ENV", "live")
        result = check_ip_whitelist(
            current_ip="1.1.1.1",
            whitelisted_ip="2.2.2.2",
            redis_client=mock_redis,
        )
        assert result is False
        mock_redis.set.assert_called_with(IP_FREEZE_REDIS_KEY, "FROZEN_IP_MISMATCH")
    finally:
        object.__setattr__(settings, "MACROS_ENV", orig)


def test_ip_guard_paper_mode_warns_only():
    """Paper mode logs warning on mismatch and returns True without freezing."""
    from config import settings
    mock_redis = MagicMock()
    orig = settings.MACROS_ENV
    try:
        object.__setattr__(settings, "MACROS_ENV", "paper")
        result = check_ip_whitelist(
            current_ip="1.1.1.1",
            whitelisted_ip="2.2.2.2",
            redis_client=mock_redis,
        )
        assert result is True
        # Must NOT have set freeze key
        mock_redis.set.assert_not_called()
    finally:
        object.__setattr__(settings, "MACROS_ENV", orig)
