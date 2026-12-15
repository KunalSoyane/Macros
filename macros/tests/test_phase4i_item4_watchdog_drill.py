"""
tests/test_phase4i_item4_watchdog_drill.py

Phase 4i Item 4: Watchdog alert dedup drill.
Proves check_exec_heartbeat fires exactly ONE outage alert and ONE recovery alert
over multiple consecutive Redis error checks.
No real network calls; MockAlerter captures all calls.
"""
import pytest
import redis as redis_lib

from exec.watchdog import check_exec_heartbeat, reset_redis_outage_state


class MockAlerter:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def is_configured(self):
        return True

    def send_alert(self, title, description=None, color=0, fields=None, *, message=None):
        self.calls.append((title, description or message or ""))
        return True


class _AlwaysFailRedis:
    """Fake Redis client that always raises ConnectionError."""
    def ping(self):
        raise redis_lib.exceptions.ConnectionError("mock: Redis unavailable")
    def get(self, key):
        raise redis_lib.exceptions.ConnectionError("mock: Redis unavailable")
    def set(self, *a, **kw):
        raise redis_lib.exceptions.ConnectionError("mock: Redis unavailable")
    def delete(self, *a, **kw):
        raise redis_lib.exceptions.ConnectionError("mock: Redis unavailable")


class _HealthyRedis:
    """Fake Redis client that returns a fresh heartbeat."""
    def ping(self):
        return True
    def get(self, key):
        import time
        if "heartbeat" in key:
            return str(time.time() - 5)  # 5s old — healthy
        return None  # OUTAGE_FLAG_KEY not set
    def set(self, *a, **kw):
        return True
    def delete(self, *a, **kw):
        return True


def test_watchdog_outage_exactly_one_alert_then_one_recovery():
    """Over 3 consecutive error checks + 2 recovery checks, expect 2 total alerts."""
    alerter = MockAlerter()
    reset_redis_outage_state()

    bad_r = _AlwaysFailRedis()
    good_r = _HealthyRedis()

    # 3 consecutive outage checks -> exactly 1 outage alert
    for i in range(3):
        ok, msg = check_exec_heartbeat(redis_client=bad_r, alerter=alerter, open_positions=0)
        assert not ok, f"Check {i+1} should be unhealthy"
    assert len(alerter.calls) == 1, f"Expected 1 alert after 3 error checks, got {len(alerter.calls)}"
    assert "CRITICAL" in alerter.calls[0][0] and "cannot read Redis" in alerter.calls[0][0]

    # Recovery: 2 checks -> exactly 1 recovery alert
    ok1, _ = check_exec_heartbeat(redis_client=good_r, alerter=alerter, open_positions=0)
    assert ok1
    ok2, _ = check_exec_heartbeat(redis_client=good_r, alerter=alerter, open_positions=0)
    assert ok2

    assert len(alerter.calls) == 2, f"Expected 2 total alerts, got {len(alerter.calls)}"
    assert "RECOVERED" in alerter.calls[1][0]

    # Confirm types
    outage_alerts = [t for t, _ in alerter.calls if "cannot read Redis" in t]
    recovery_alerts = [t for t, _ in alerter.calls if "RECOVERED" in t]
    assert len(outage_alerts) == 1
    assert len(recovery_alerts) == 1
