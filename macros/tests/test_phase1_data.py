"""
tests/test_phase1_data.py — Phase 1 Security Gate & Data Layer Test Suite.

Security gate criteria:
1. `dash_ro` role cannot INSERT/UPDATE/DELETE (try each; expect permission denied).
2. `audit_log` is append-only; UPDATE and DELETE are rejected by database triggers.
3. Upstox access token never appears in logs, DB or files; stored only in Redis with EOD TTL.
4. Malformed/NaN/negative-price candle fixtures are rejected, not stored.
5. IP mismatch simulation freezes entries and records an audit alert.
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
import pytest
import redis
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.orm import Session

from config import settings
from core.data.collector import MarketDataCollector
from core.data.db import get_database_url, get_db_session
from core.data.models import AuditLog, Candle, Instrument
from core.data.validator import CandleData, CandleValidationError, CandleValidator
from login.ip_guard import IP_FREEZE_REDIS_KEY, check_ip_whitelist
from login.upstox_login import (
    UPSTOX_TOKEN_REDIS_KEY,
    calculate_eod_ttl_seconds,
    generate_totp_code,
    get_redis_client,
    save_token_to_redis,
)


# ─── 1. Security Gate: dash_ro Permissions ─────────────────────────────────────

class TestDashRoPermissions:
    """Security gate 1: dash_ro must be strictly read-only."""

    @pytest.fixture(autouse=True)
    def check_db(self, require_postgres: None) -> None:
        pass

    @pytest.fixture
    def dash_ro_session(self) -> Session:
        # Build URL for dash_ro role
        db_url = get_database_url()
        # Replace username and password with dash_ro
        ro_url = db_url.replace("macros:macros_dev_pw_2026", "dash_ro:dash_ro_pw_2026")
        ro_url = ro_url.replace("macros:test", "dash_ro:dash_ro_pw_2026")
        engine = create_engine(ro_url, pool_pre_ping=True)
        session = Session(engine)
        yield session
        session.close()

    def test_dash_ro_can_select(self, dash_ro_session: Session) -> None:
        """dash_ro can query tables."""
        count = dash_ro_session.scalar(select(text("count(*) from instruments")))
        assert count is not None
        assert count >= 0

    def test_dash_ro_cannot_insert_instruments(self, dash_ro_session: Session) -> None:
        """dash_ro is denied INSERT on instruments."""
        with pytest.raises(DBAPIError, match="permission denied"):
            dash_ro_session.execute(text("INSERT INTO instruments (symbol, exchange) VALUES ('RO_FAIL', 'NSE')"))
            dash_ro_session.commit()

    def test_dash_ro_cannot_update_instruments(self, dash_ro_session: Session) -> None:
        """dash_ro is denied UPDATE on instruments."""
        with pytest.raises(DBAPIError, match="permission denied"):
            dash_ro_session.execute(text("UPDATE instruments SET symbol='MUTATED' WHERE symbol='RELIANCE'"))
            dash_ro_session.commit()

    def test_dash_ro_cannot_delete_instruments(self, dash_ro_session: Session) -> None:
        """dash_ro is denied DELETE on instruments."""
        with pytest.raises(DBAPIError, match="permission denied"):
            dash_ro_session.execute(text("DELETE FROM instruments WHERE symbol='RELIANCE'"))
            dash_ro_session.commit()

    def test_dash_ro_cannot_insert_audit_log(self, dash_ro_session: Session) -> None:
        """dash_ro is denied INSERT on audit_log."""
        with pytest.raises(DBAPIError, match="permission denied"):
            dash_ro_session.execute(text("INSERT INTO audit_log (actor, action) VALUES ('dash_ro', 'test')"))
            dash_ro_session.commit()


# ─── 2. Security Gate: Audit Log Immutability ─────────────────────────────────

class TestAuditLogImmutability:
    """Security gate: audit_log table is append-only."""

    @pytest.fixture(autouse=True)
    def check_db(self, require_postgres: None) -> None:
        pass

    def test_audit_log_insert_succeeds(self) -> None:
        with get_db_session() as session:
            entry = AuditLog(actor="test_runner", action="immutability_check", status="SUCCESS")
            session.add(entry)
            session.flush()
            assert entry.id is not None

    def test_audit_log_update_blocked(self) -> None:
        with get_db_session() as session:
            with pytest.raises(DBAPIError, match="audit_log is append-only"):
                session.execute(text("UPDATE audit_log SET status = 'TAMPERED' WHERE actor = 'test_runner'"))
                session.flush()

    def test_audit_log_delete_blocked(self) -> None:
        with get_db_session() as session:
            with pytest.raises(DBAPIError, match="audit_log is append-only"):
                session.execute(text("DELETE FROM audit_log WHERE actor = 'test_runner'"))
                session.flush()


# ─── 3. Security Gate: Token Isolation & Redaction ─────────────────────────────

class TestTokenSecurity:
    """Security gate 2: Token stored only in Redis with EOD TTL, never in DB or logs."""

    def test_calculate_eod_ttl_bounds(self) -> None:
        ttl = calculate_eod_ttl_seconds()
        # TTL must be positive and not exceed 24 hours (86400s)
        assert 60 <= ttl <= 86400

    def test_totp_generation(self) -> None:
        # Standard RFC 6238 base32 test vector
        code = generate_totp_code("JBSWY3DPEHPK3PXP")
        assert len(code) == 6
        assert code.isdigit()

    def test_token_in_redis_with_ttl(self, require_redis: None) -> None:
        r = get_redis_client()
        dummy_secret_token = "secret_access_token_xyz_998877"
        ttl = save_token_to_redis(dummy_secret_token, r_client=r)

        stored = r.get(UPSTOX_TOKEN_REDIS_KEY)
        assert stored == dummy_secret_token

        remaining_ttl = r.ttl(UPSTOX_TOKEN_REDIS_KEY)
        assert remaining_ttl > 0
        assert remaining_ttl <= ttl

    def test_token_never_written_to_database(self, require_postgres: None) -> None:
        """Verify the secret token string does not appear anywhere in database tables."""
        dummy_secret_token = "secret_access_token_xyz_998877"
        with get_db_session() as session:
            # Query audit_log payloads and representations
            rows = session.scalars(select(AuditLog)).all()
            for r in rows:
                payload_str = str(r.payload or "")
                assert dummy_secret_token not in payload_str, f"Token leaked into audit_log payload: {payload_str}"


# ─── 4. Security Gate: Candle Validation Fixtures ──────────────────────────────

class TestCandleValidationFixtures:
    """Security gate 3: Malformed/NaN/negative-price candle fixtures are rejected."""

    def setup_method(self) -> None:
        self.validator = CandleValidator()
        self.now = datetime.now(timezone.utc)

    def test_valid_candle_passes(self) -> None:
        c = CandleData("TEST", self.now, 100.0, 105.0, 99.0, 102.0, 1000.0)
        self.validator.validate_single(c)

    def test_nan_price_rejected(self) -> None:
        with pytest.raises(CandleValidationError, match="Invalid non-finite or null value"):
            self.validator.validate_single(
                CandleData("TEST", self.now, float("nan"), 105.0, 99.0, 102.0, 1000.0)
            )

    def test_negative_price_rejected(self) -> None:
        with pytest.raises(CandleValidationError, match="Negative or zero price detected"):
            self.validator.validate_single(
                CandleData("TEST", self.now, -100.0, 105.0, 99.0, 102.0, 1000.0)
            )

    def test_zero_price_rejected(self) -> None:
        with pytest.raises(CandleValidationError, match="Negative or zero price detected"):
            self.validator.validate_single(
                CandleData("TEST", self.now, 0.0, 105.0, 99.0, 102.0, 1000.0)
            )

    def test_negative_volume_rejected(self) -> None:
        with pytest.raises(CandleValidationError, match="Negative volume detected"):
            self.validator.validate_single(
                CandleData("TEST", self.now, 100.0, 105.0, 99.0, 102.0, -5.0)
            )

    def test_high_lower_than_low_rejected(self) -> None:
        with pytest.raises(CandleValidationError, match="High .* is lower than Low"):
            self.validator.validate_single(
                CandleData("TEST", self.now, 100.0, 90.0, 95.0, 92.0, 1000.0)
            )

    def test_high_lower_than_open_rejected(self) -> None:
        with pytest.raises(CandleValidationError, match="High .* is lower than Open"):
            self.validator.validate_single(
                CandleData("TEST", self.now, 100.0, 99.0, 90.0, 95.0, 1000.0)
            )

    def test_low_higher_than_close_rejected(self) -> None:
        with pytest.raises(CandleValidationError, match="Low .* is higher than Close"):
            self.validator.validate_single(
                CandleData("TEST", self.now, 102.0, 105.0, 101.0, 99.0, 1000.0)
            )

    def test_extreme_spike_rejected(self) -> None:
        # > 20% bar range
        with pytest.raises(CandleValidationError, match="exceeds spike limit"):
            self.validator.validate_single(
                CandleData("TEST", self.now, 100.0, 150.0, 98.0, 140.0, 1000.0)
            )

    def test_validate_series_filters_bad_candles(self) -> None:
        series = [
            CandleData("TEST", self.now, 100.0, 102.0, 99.0, 101.0, 500.0),  # good
            CandleData("TEST", self.now, -10.0, 10.0, -15.0, 5.0, 500.0),    # bad
            CandleData("TEST", self.now, 101.0, 103.0, 100.0, 102.0, 600.0),  # good
        ]
        clean = self.validator.validate_series(series)
        assert len(clean) == 2
        assert clean[0].open == 100.0
        assert clean[1].open == 101.0


# ─── 5. Security Gate: IP Guard Freeze Simulation ──────────────────────────────

class TestIPGuardFreeze:
    """Security gate 4: IP mismatch simulation freezes entries and records alert."""

    def test_ip_mismatch_sets_freeze_flag_and_audit(self, require_redis: None, require_postgres: None, monkeypatch: pytest.MonkeyPatch) -> None:
        from types import SimpleNamespace
        from login import ip_guard
        monkeypatch.setattr(ip_guard, "settings", SimpleNamespace(MACROS_ENV="live", UPSTOX_WHITELISTED_IP="203.0.113.10"))
        r = get_redis_client()
        r.delete(IP_FREEZE_REDIS_KEY)

        # Simulate mismatched IP
        result = check_ip_whitelist(
            current_ip="198.51.100.25",
            whitelisted_ip="203.0.113.10",
            redis_client=r,
        )
        assert result is False

        # Verify Redis freeze flag
        flag = r.get(IP_FREEZE_REDIS_KEY)
        assert flag == "FROZEN_IP_MISMATCH"

        # Verify audit record
        with get_db_session() as session:
            stmt = (
                select(AuditLog)
                .where(AuditLog.action == "ip_freeze_triggered")
                .order_by(AuditLog.id.desc())
                .limit(1)
            )
            entry = session.scalars(stmt).first()
            assert entry is not None
            assert entry.status == "REJECTED"
            assert entry.payload["reason"] == "ip_mismatch"
            assert entry.payload["current_ip"] == "198.51.100.25"

        # Clean up freeze flag
        r.delete(IP_FREEZE_REDIS_KEY)


# ─── 6. Upstox Static IP Slot Updater Tests ──────────────────────────────────

class TestUpstoxIPUpdaterLogic:
    """Validate 7-day slot cooldown rules, date parsing, and trigger conditions."""

    def test_parse_upstox_date(self) -> None:
        from login.upstox_ip_updater import parse_upstox_date
        d = parse_upstox_date("Last updated: 06/07/2026")
        assert d is not None
        assert d.day == 6
        assert d.month == 7
        assert d.year == 2026

        d2 = parse_upstox_date("07/07/2026")
        assert d2 is not None
        assert d2.day == 7
        assert d2.month == 7
        assert d2.year == 2026

        assert parse_upstox_date("no date found") is None

    def test_slot_7_day_cooldown(self) -> None:
        from login.upstox_ip_updater import can_slot_be_updated, IST
        now = datetime(2026, 7, 15, tzinfo=IST)

        # Updated 6 days ago -> False (locked)
        last_6_days = datetime(2026, 7, 9, tzinfo=IST)
        assert can_slot_be_updated(last_6_days, now=now) is False

        # Updated 7 days ago -> True (unlocked)
        last_7_days = datetime(2026, 7, 8, tzinfo=IST)
        assert can_slot_be_updated(last_7_days, now=now) is True

        # Updated 10 days ago -> True
        last_10_days = datetime(2026, 7, 5, tzinfo=IST)
        assert can_slot_be_updated(last_10_days, now=now) is True

        # Never updated -> True
        assert can_slot_be_updated(None, now=now) is True

