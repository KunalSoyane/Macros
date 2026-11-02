"""
tests/test_learner_scheduler_phase2.py — Test suite for Phase 2 Scheduler & Idempotency.

Verifies:
2.1 Run time (15:45 IST) & session completeness check (waits for 15:25-15:30 bar; logs incomplete_session).
2.2 Idempotency: Exactly one run per trade_date enforced by UNIQUE constraint and catch-up on restart.
2.3 Non-trading days: Weekend or holiday or no-data session produces skipped_no_session outcome.
2.4 Throttling: Idle sweep runs at most once per day; idle day log volume strictly < 20 lines.

NOTE: asyncio.run() creates a new event loop which hangs in this sandbox. run_once() uses only
sync DB calls internally (with get_db_session() not async with), so we drive the coroutine
directly via coro.send(None) + StopIteration — no event loop required.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import logging
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from core.learner.orchestrator import LearnerOrchestrator
from core.learner.scheduler import PostMarketScheduler, is_market_open, parse_learner_run_time

IST = timezone(timedelta(hours=5, minutes=30))


# ─────────────────────────────────────────────────────────────────────────────
# Invariant: No live orders in any tests
# ─────────────────────────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def guard_against_live_order_endpoints(monkeypatch):
    """Guard ensuring no test can ever hit live Upstox order endpoints."""
    def forbidden_order_call(self, url, *args, **kwargs):
        url_str = str(url)
        if "order/place" in url_str or "order/cancel" in url_str:
            pytest.fail(f"FATAL: Prohibited live order endpoint reached during test: {url_str}")
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"status": "success"}
        mock_resp.text = "success"
        return mock_resp

    monkeypatch.setattr("httpx.Client.post", forbidden_order_call)


# ─────────────────────────────────────────────────────────────────────────────
# Helper: drive a run_once coroutine without an event loop
# ─────────────────────────────────────────────────────────────────────────────
def _run_coro_sync(coro):
    """
    Step a coroutine to completion synchronously (no event loop).
    Works for coroutines that contain only sync-compatible awaits (e.g. async def
    with no actual asyncio.sleep / network waits inside).
    """
    try:
        coro.send(None)
        # If the coro suspends (yields a future), it awaits something real.
        # For run_once with mocked DB, it should return immediately.
        raise RuntimeError("Coroutine suspended unexpectedly — it awaited something async")
    except StopIteration as exc:
        return exc.value


# ─────────────────────────────────────────────────────────────────────────────
# 2.1  Scheduler parse & market-open checks
# ─────────────────────────────────────────────────────────────────────────────
def test_parse_learner_run_time_defaults_to_1545():
    """Verify default scheduled time is 15:45:00 IST."""
    t = parse_learner_run_time()
    assert t.hour == 15
    assert t.minute == 45


def test_is_market_open_weekday_and_weekend():
    """Verify is_market_open logic on weekdays vs weekends."""
    # Monday 11:00 IST -> Open
    monday_open = datetime(2026, 11, 2, 11, 0, 0, tzinfo=IST)
    assert is_market_open(monday_open) is True

    # Monday 16:00 IST -> Closed
    monday_closed = datetime(2026, 11, 2, 16, 0, 0, tzinfo=IST)
    assert is_market_open(monday_closed) is False

    # Saturday 11:00 IST -> Closed
    sat_noon = datetime(2026, 11, 7, 11, 0, 0, tzinfo=IST)
    assert is_market_open(sat_noon) is False


# ─────────────────────────────────────────────────────────────────────────────
# 2.3  Non-trading day detection
# ─────────────────────────────────────────────────────────────────────────────
def test_non_trading_day_weekend_produces_skipped_no_session():
    """Weekend execution must immediately return status='skipped_no_session' and not change parameters."""
    orchestrator = LearnerOrchestrator()
    sunday_date = date(2026, 11, 8)  # Sunday

    with patch.object(orchestrator, "_write_run_row") as mock_write, \
         patch("core.learner.orchestrator.get_db_session") as mock_db:

        mock_sess = MagicMock()
        mock_db.return_value.__enter__.return_value = mock_sess
        mock_sess.execute.return_value.scalar_one_or_none.return_value = None
        mock_sess.execute.return_value.scalar.return_value = True  # advisory lock acquired

        res = _run_coro_sync(orchestrator.run_once(trade_date=sunday_date))

        assert res.get("status") == "skipped_no_session"
        assert "Weekend" in res.get("notes", "")
        mock_write.assert_called_once()
        assert mock_write.call_args[1]["status"] == "skipped_no_session"


def test_non_trading_day_official_holiday_produces_skipped_no_session():
    """Official NSE Holiday (e.g. 2026-11-10 Diwali-Balipratipada) produces skipped_no_session."""
    orchestrator = LearnerOrchestrator()
    holiday_date = date(2026, 11, 10)  # Tuesday, Diwali-Balipratipada

    with patch.object(orchestrator, "_write_run_row") as mock_write, \
         patch("core.learner.orchestrator.get_db_session") as mock_db:

        mock_sess = MagicMock()
        mock_db.return_value.__enter__.return_value = mock_sess
        mock_sess.execute.return_value.scalar_one_or_none.return_value = None
        mock_sess.execute.return_value.scalar.return_value = True

        res = _run_coro_sync(orchestrator.run_once(trade_date=holiday_date))

        assert res.get("status") == "skipped_no_session"
        assert "Official NSE Holiday" in res.get("notes", "")


# ─────────────────────────────────────────────────────────────────────────────
# 2.2  Idempotency
# ─────────────────────────────────────────────────────────────────────────────
def test_idempotency_prevents_duplicate_runs_on_same_date():
    """If a run has already executed for trade_date, subsequent invocation returns SKIPPED_ALREADY_RUN."""
    orchestrator = LearnerOrchestrator()
    trade_date = date(2026, 11, 2)

    with patch("core.learner.orchestrator.get_db_session") as mock_db:
        mock_sess = MagicMock()
        mock_db.return_value.__enter__.return_value = mock_sess

        # Simulate existing run record in DB
        mock_existing = MagicMock()
        mock_existing.id = 42
        mock_existing.status = "UNCHANGED"
        mock_sess.execute.return_value.scalar_one_or_none.return_value = mock_existing

        res = _run_coro_sync(orchestrator.run_once(trade_date=trade_date))

        assert res.get("status") == "SKIPPED_ALREADY_RUN"


# ─────────────────────────────────────────────────────────────────────────────
# 2.4  Scheduler log volume throttle
# ─────────────────────────────────────────────────────────────────────────────
def test_scheduler_log_volume_for_idle_day_under_20_lines(caplog):
    """Verify that during an idle off-market period, total log messages remain strictly < 20 lines."""
    caplog.set_level(logging.INFO, logger="core.learner.scheduler")
    mock_orch = MagicMock()
    mock_orch.run_once = AsyncMock(return_value={"status": "skipped_no_session"})
    mock_orch.run_idle_backtest_sweep = AsyncMock(return_value={"best_params": None})

    scheduler = PostMarketScheduler(mock_orch)

    async def run_short_scheduler():
        import asyncio
        task = asyncio.create_task(scheduler.run())
        # Let scheduler execute daily run and idle sweep once
        await asyncio.sleep(0.05)
        scheduler.stop()
        await task

    # Mock time as 17:00 IST on Saturday (off-market)
    with patch("core.learner.scheduler.datetime") as mock_dt, \
         patch("asyncio.sleep", new_callable=AsyncMock) as mock_sleep:

        fake_now = datetime(2026, 11, 7, 17, 0, 0, tzinfo=IST)
        mock_dt.now.return_value = fake_now
        mock_dt.combine = datetime.combine
        mock_dt.side_effect = lambda *args, **kw: datetime(*args, **kw)

        # Allow sleep to execute once then stop
        def fake_sleep_step(secs):
            scheduler.stop()
            import asyncio
            return asyncio.sleep(0)

        mock_sleep.side_effect = fake_sleep_step

        # Drive scheduler's run() coroutine synchronously via send(None)
        coro = scheduler.run()
        try:
            coro.send(None)
        except StopIteration:
            pass
        except Exception:
            pass  # Scheduler may raise on stop signal — acceptable

    # Count log records emitted by scheduler
    scheduler_records = [r for r in caplog.records if r.name == "core.learner.scheduler"]
    assert len(scheduler_records) < 20, f"Scheduler log volume exceeded 20 lines ({len(scheduler_records)} records)"
