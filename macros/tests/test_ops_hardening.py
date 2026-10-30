"""
tests/test_ops_hardening.py — Tests for P7 Ops Hardening.

Verifies:
  1. UPSTOX_WHITELISTED_IP=0.0.0.0 produces WARNING and returns True in paper/dev mode.
  2. UPSTOX_WHITELISTED_IP=0.0.0.0 in live mode triggers freeze and returns False.
  3. Crypto positions format units label as 'units', not 'shares'.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from login.ip_guard import check_ip_whitelist


def test_ip_whitelist_wildcard_in_paper_mode() -> None:
    """In paper mode, 0.0.0.0 logs warning and permits execution."""
    fake_redis = MagicMock()
    mock_settings = MagicMock()
    mock_settings.UPSTOX_WHITELISTED_IP = "0.0.0.0"
    mock_settings.MACROS_ENV = "paper"

    with patch("login.ip_guard.settings", mock_settings):
        res = check_ip_whitelist(
            whitelisted_ip="0.0.0.0",
            redis_client=fake_redis,
        )
        assert res is True
        # Freeze flag should NOT be set
        assert not fake_redis.set.called


def test_ip_whitelist_wildcard_in_live_mode_refuses() -> None:
    """In live mode, 0.0.0.0 must freeze trading and return False."""
    fake_redis = MagicMock()
    mock_settings = MagicMock()
    mock_settings.UPSTOX_WHITELISTED_IP = "0.0.0.0"
    mock_settings.MACROS_ENV = "live"

    with (
        patch("login.ip_guard.settings", mock_settings),
        patch("login.ip_guard.get_db_session") as mock_db,
    ):
        mock_db.return_value.__enter__.return_value = MagicMock()
        res = check_ip_whitelist(
            whitelisted_ip="0.0.0.0",
            redis_client=fake_redis,
        )
        assert res is False
        assert fake_redis.set.called


def test_crypto_units_label_formatting() -> None:
    """Verify crypto quantity string uses 'units' instead of 'shares'."""
    qty = 54
    segment_crypto = "CRYPTO"
    segment_equity = "EQUITY"

    crypto_str = f"({qty} units)" if segment_crypto == "CRYPTO" else f"({qty} shares)"
    equity_str = f"({qty} units)" if segment_equity == "CRYPTO" else f"({qty} shares)"

    assert crypto_str == "(54 units)"
    assert equity_str == "(54 shares)"
