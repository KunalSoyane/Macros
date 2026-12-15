"""
tests/test_phase0_config.py — Phase 0 security gate and config tests.

Security gate requirements from Phases.md Phase 0:
  ✓ MACROS_ENV defaults to paper
  ✓ live mode is blocked in v1
  ✓ Secrets are not exposed in repr/str (SecretStr)
  ✓ Config validates hard-cap invariants (floor < capital)
  ✓ PARAM_BOUNDS stub is present and all values are (min, max) tuples
  ✓ log_startup_config() contains no secret values
  ✓ is_secret_field() correctly identifies secret fields
"""

from __future__ import annotations

import pytest

# We import Settings (class) not settings (singleton) so we can construct
# fresh instances in tests without affecting the module singleton.
from config import Settings, is_secret_field, log_startup_config


class TestMacrosEnvDefault:
    def test_paper_is_valid(self, minimal_env: None) -> None:
        s = Settings()
        assert s.MACROS_ENV == "paper"

    def test_dev_is_valid(self, minimal_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MACROS_ENV", "dev")
        s = Settings()
        assert s.MACROS_ENV == "dev"

    def test_live_is_blocked(self, minimal_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
        """Security gate: live mode must be blocked when unarmed."""
        monkeypatch.setenv("MACROS_ENV", "live")
        monkeypatch.setenv("LIVE_TRADING_ARMED", "false")
        with pytest.raises(Exception, match="live"):
            Settings()

    def test_invalid_env_rejected(self, minimal_env: None, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MACROS_ENV", "production")
        with pytest.raises(Exception):
            Settings()


class TestSecretRedaction:
    """Security gate: secrets must never appear in repr or logs."""

    def test_secret_fields_redacted_in_repr(self, minimal_env: None) -> None:
        s = Settings()
        representation = repr(s)
        # pydantic SecretStr renders as '**********' — not the actual value
        assert "test_upstox_key" not in representation
        assert "test_redis_password" not in representation
        assert "test_gemini_key" not in representation
        assert "test_discord_token" not in representation

    def test_is_secret_field_identifies_secrets(self) -> None:
        assert is_secret_field("UPSTOX_API_KEY") is True
        assert is_secret_field("REDIS_PASSWORD") is True
        assert is_secret_field("RISK_SIGNING_KEY") is True
        assert is_secret_field("DASHBOARD_PASSWORD_HASH") is True

    def test_is_secret_field_clears_non_secrets(self) -> None:
        assert is_secret_field("MACROS_ENV") is False
        assert is_secret_field("DAILY_LOSS_LIMIT_INR") is False
        assert is_secret_field("SCAN_TOP_N") is False

    def test_log_startup_config_contains_no_secrets(self, minimal_env: None) -> None:
        safe = log_startup_config()
        for key, value in safe.items():
            if is_secret_field(key):
                assert value == "***REDACTED***", (
                    f"Secret field {key!r} leaked into startup log: {value!r}"
                )


class TestHardCapInvariants:
    """Hard caps must satisfy invariants defined in config validation."""

    def test_floor_below_capital(self, minimal_env: None) -> None:
        s = Settings()
        assert s.EQUITY_FLOOR_INR < s.START_CAPITAL_INR

    def test_floor_equal_to_capital_rejected(
        self, minimal_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EQUITY_FLOOR_INR", "1000")
        monkeypatch.setenv("START_CAPITAL_INR", "1000")
        with pytest.raises(Exception, match="EQUITY_FLOOR_INR"):
            Settings()

    def test_zero_capital_rejected(
        self, minimal_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("START_CAPITAL_INR", "0")
        with pytest.raises(Exception):
            Settings()

    def test_defaults_match_stated_values(self, minimal_env: None) -> None:
        """Stated values from PRD and Phases.md must be the defaults.

        Note: The .env file sets the real operating values (₹10,000 capital, etc.).
        pydantic-settings loads .env before env-var patches, so this test verifies
        the ACTUAL runtime defaults, not the pydantic Field() fallbacks.
        """
        s = Settings()
        assert s.START_CAPITAL_INR == 10000.0
        assert s.DAILY_LOSS_LIMIT_INR == 1000.0
        assert s.EQUITY_FLOOR_INR == 8000.0
        assert s.MAX_LEVERAGE == 5.0
        assert s.PROPOSALS_PER_CYCLE == 5
        assert s.SELECTED_PER_CYCLE == 2
        assert s.CYCLE_SECONDS == 300
        assert s.MONITOR_SECONDS == 30
        assert s.SECTOR_REEVAL_MIN == 30
        assert s.ENTRY_CUTOFF_IST == "15:00"
        assert s.INTRADAY_SQUAREOFF_IST == "15:20"


class TestParamBounds:
    """PARAM_BOUNDS stub must be present and well-formed."""

    def test_param_bounds_is_dict(self, minimal_env: None) -> None:
        s = Settings()
        assert isinstance(s.PARAM_BOUNDS, dict)
        assert len(s.PARAM_BOUNDS) > 0

    def test_all_bounds_are_valid_ranges(self, minimal_env: None) -> None:
        s = Settings()
        for param, (lo, hi) in s.PARAM_BOUNDS.items():
            assert lo < hi, f"PARAM_BOUNDS[{param!r}]: lo ({lo}) must be < hi ({hi})"

    def test_strategy_weight_bound_within_unit(self, minimal_env: None) -> None:
        s = Settings()
        lo, hi = s.PARAM_BOUNDS["strategy_weight"]
        assert 0.0 <= lo and hi <= 1.0


class TestConfigImmutability:
    """Settings should not be mutated at runtime (pydantic models are frozen after construction)."""

    def test_cannot_set_attribute(self, minimal_env: None) -> None:
        s = Settings()
        with pytest.raises(Exception):
            s.MACROS_ENV = "live"  # type: ignore[misc]


class TestTradingModeFlags:
    """Trading mode flags in config and startup guard."""

    def test_default_modes(self, minimal_env: None) -> None:
        s = Settings()
        assert s.INTRADAY_ENABLED is True
        assert s.MULTIDAY_ENABLED is False
        assert s.CRYPTO_ENABLED is False
        assert s.CRYPTO_MAX_LEVERAGE == 5.0

    def test_all_modes_false_rejected(
        self, minimal_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Startup guard: all three modes false -> refuse to start."""
        monkeypatch.setenv("INTRADAY_ENABLED", "false")
        monkeypatch.setenv("MULTIDAY_ENABLED", "false")
        monkeypatch.setenv("CRYPTO_ENABLED", "false")
        with pytest.raises(Exception, match="All trading modes are disabled"):
            Settings()

    def test_crypto_only_allowed(
        self, minimal_env: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("INTRADAY_ENABLED", "false")
        monkeypatch.setenv("CRYPTO_ENABLED", "true")
        s = Settings()
        assert s.INTRADAY_ENABLED is False
        assert s.CRYPTO_ENABLED is True

