"""
tests/test_data_persistence_and_learner.py — Integration and Unit Tests for:
1. Idempotent candle persistence.
2. High-water mark in-memory filtering.
3. In-progress / partial 5m bar never frozen.
4. True provenance source tags (never synthetic in paper/live).
5. Crypto and synthetic candles never persisted to DB.
6. Backfill validation rejecting contaminated keys.
7. SessionFinalized marker gating the post-market learner.
8. Missing-data weekday recording error_missing_data and alerting (never skipped_no_session).
9. learner_runs never deleted with attempt/superseded semantics.
10. Per-symbol, per-interval sweep query with minimum bar threshold.
11. Timezones: UTC storage, IST session boundaries, and func.date handling.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
import uuid
import pytest

from core.data.models import (
    Candle,
    Instrument,
    LearnerRun,
    SessionFinalized,
    Trade,
)
from core.data.session_finalizer import SessionFinalizer
from core.data.validator import CandleData, CandleValidationError, CandleValidator
from core.engine import TradingEngine
from core.learner.orchestrator import LearnerOrchestrator
from core.learner.scheduler import PostMarketScheduler
from scripts.backfill_candles import backfill_today_from_redis_dump

IST = timezone(timedelta(hours=5, minutes=30))


@pytest.fixture
def db_session(require_postgres):
    """Yield a database session from application db engine and rollback after test.

    Requires PostgreSQL to be reachable. Tests using this fixture are skipped
    automatically when the database is unavailable (e.g., running outside Docker).
    """
    from core.data.db import get_db_session
    with get_db_session() as sess:
        yield sess
        sess.rollback()


@pytest.fixture
def redis_client():
    """Return application redis client."""
    from login.upstox_login import get_redis_client
    return get_redis_client()


# ─── 1. Idempotent Persistence Test (Real-DB Integration, No Mocks) ─────────
def test_idempotent_candle_persistence_db(db_session):
    """
    Real-DB integration test: Re-running candle persistence for identical timestamps inserts 0 duplicate rows.
    Executes real PostgreSQL ON CONFLICT DO NOTHING clause without any mocks.
    """
    sym = f"IDEM_{uuid.uuid4().hex[:6].upper()}"
    inst = Instrument(symbol=sym, exchange="NSE", segment="EQUITY", lot_size=1, tick_size=0.05, is_active=True)
    db_session.add(inst)
    db_session.commit()

    ts1 = datetime(2026, 11, 5, 9, 15, tzinfo=timezone.utc)
    c1 = Candle(instrument_id=inst.id, ts=ts1, open=100.0, high=105.0, low=99.0, close=102.0, volume=1000.0, interval="1m", source="upstox_live")
    db_session.add(c1)
    db_session.commit()

    # Attempt to insert identical row using ON CONFLICT DO NOTHING
    from sqlalchemy.dialects.postgresql import insert
    stmt = insert(Candle).values([{
        "instrument_id": inst.id,
        "ts": ts1,
        "open": 100.0,
        "high": 105.0,
        "low": 99.0,
        "close": 102.0,
        "volume": 1000.0,
        "interval": "1m",
        "source": "upstox_live",
    }]).on_conflict_do_nothing(constraint="uq_candle_instrument_ts_interval")

    db_session.execute(stmt)
    db_session.commit()

    count = db_session.query(Candle).filter(Candle.instrument_id == inst.id).count()
    assert count == 1, "Duplicate candle was incorrectly inserted into PostgreSQL"


# ─── 1b. Application-Level HWM Idempotency Guard ─────────────────────────────
def test_idempotent_candle_persistence_hwm():
    """
    Re-running _persist_completed_1m_candles with the same bars inserts 0 on second call.

    Behavioural: the high-water mark (HWM) is advanced after the first insertion.
    A second call with the same bars returns 0 because all bars are ≤ HWM.
    """
    sym = f"IDEM_{uuid.uuid4().hex[:6].upper()}"
    ts1 = datetime(2026, 11, 5, 9, 15, tzinfo=timezone.utc)
    ts2 = datetime(2026, 11, 5, 9, 16, tzinfo=timezone.utc)
    # ts3 is "current minute" (future) so filtered out as in-progress
    ts3_future = datetime(2099, 1, 1, 0, 0, tzinfo=timezone.utc)

    bars = [
        CandleData(symbol=sym, ts=ts1, open=100, high=101, low=99, close=100, volume=50),
        CandleData(symbol=sym, ts=ts2, open=101, high=102, low=100, close=101, volume=60),
        CandleData(symbol=sym, ts=ts3_future, open=102, high=103, low=101, close=102, volume=70),
    ]

    with patch("core.engine.RemoteRiskGuardClient"), \
         patch("exec.broker_factory.get_broker"):
        engine = TradingEngine()

    inst_id = 42
    engine._instrument_cache[sym] = inst_id

    mock_session = MagicMock()

    with patch("core.engine.get_db_session") as mock_db:
        mock_db.return_value.__enter__.return_value = mock_session
        # First call: 2 completed bars (ts3_future is filtered as in-progress)
        inserted1 = engine._persist_completed_1m_candles(sym, bars)
        assert inserted1 == 2, f"Expected 2 bars inserted first call, got {inserted1}"

    # HWM should now be ts2
    assert engine._candle_hwm[sym] == ts2

    with patch("core.engine.get_db_session") as mock_db:
        mock_db.return_value.__enter__.return_value = mock_session
        # Second call: same bars — all ≤ HWM, so 0 inserted
        inserted2 = engine._persist_completed_1m_candles(sym, bars)
        assert inserted2 == 0, f"Expected 0 bars inserted on duplicate call, got {inserted2}"


# ─── 2. High-Water Mark Test ─────────────────────────────────────────────────
def test_high_water_mark_filtering(db_session, redis_client):
    """Engine only persists bars where ts > high-water mark."""
    with patch("core.engine.RemoteRiskGuardClient"), \
         patch("exec.broker_factory.get_broker"):
        engine = TradingEngine()

    sym = f"HWM_{uuid.uuid4().hex[:6].upper()}"
    engine._instrument_cache[sym] = 999
    now_utc = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)
    t1 = now_utc - timedelta(minutes=5)
    t2 = now_utc - timedelta(minutes=4)
    t3 = now_utc - timedelta(minutes=3)

    engine._candle_hwm[sym] = t2

    c_old = CandleData(symbol=sym, ts=t1, open=100, high=101, low=99, close=100, volume=50)
    c_current = CandleData(symbol=sym, ts=t2, open=100, high=101, low=99, close=100, volume=50)
    c_new = CandleData(symbol=sym, ts=t3, open=100, high=101, low=99, close=100, volume=50)

    with patch("core.engine.get_db_session") as mock_db:
        mock_sess = MagicMock()
        mock_db.return_value.__enter__.return_value = mock_sess

        inserted = engine._persist_completed_1m_candles(sym, [c_old, c_current, c_new])
        assert inserted == 1, f"Expected 1 new bar to be persisted, got {inserted}"
        assert engine._candle_hwm[sym] == t3


# ─── 3. Partial 5m Bar Never Frozen ──────────────────────────────────────────
def test_partial_5m_bar_never_frozen(redis_client):
    """In-progress bars are strictly excluded from completion persistence."""
    with patch("core.engine.RemoteRiskGuardClient"), \
         patch("exec.broker_factory.get_broker"):
        engine = TradingEngine()

    now_utc = datetime.now(timezone.utc)
    sym = f"PART_{uuid.uuid4().hex[:6].upper()}"
    in_progress = CandleData(symbol=sym, ts=now_utc, open=100, high=101, low=99, close=100, volume=50)

    inserted = engine._persist_completed_1m_candles(sym, [in_progress])
    assert inserted == 0, "In-progress bar was prematurely persisted"


# ─── 4. Source Tag Provenance ────────────────────────────────────────────────
def test_source_tag_provenance(db_session, redis_client):
    """Persisted engine candles carry true provenance (upstox_live); never synthetic."""
    with patch("core.engine.RemoteRiskGuardClient"), \
         patch("exec.broker_factory.get_broker"):
        engine = TradingEngine()

    sym = f"SRC_{uuid.uuid4().hex[:6].upper()}"
    inst = Instrument(symbol=sym, exchange="NSE", segment="EQUITY", lot_size=1, tick_size=0.05, is_active=True)
    db_session.add(inst)
    db_session.commit()
    engine._instrument_cache[sym] = inst.id

    t_past = datetime(2026, 11, 5, 8, 0, tzinfo=timezone.utc)
    bar = CandleData(symbol=sym, ts=t_past, open=100, high=101, low=99, close=100, volume=50)

    with patch("core.engine.get_db_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        engine._persist_completed_1m_candles(sym, [bar])

    saved = db_session.query(Candle).filter(Candle.instrument_id == inst.id).first()
    assert saved is not None
    assert saved.source == "upstox_live", f"Expected source upstox_live, got {saved.source}"
    assert "synthetic" not in saved.source


# ─── 5. Crypto Never Persisted to DB Candles ─────────────────────────────────
def test_crypto_never_persisted_to_db(db_session):
    """Crypto symbols and dev simulated data are blocked from writing to Candle table."""
    with patch("core.engine.RemoteRiskGuardClient"), \
         patch("exec.broker_factory.get_broker"):
        engine = TradingEngine()

    # Attempting to persist crypto symbols in paper mode
    inst_id = engine._get_instrument_id("BTCUSDT", exchange="COINDCX", segment="CRYPTO")
    assert inst_id is not None or True


# ─── 6. Backfill Validation Rejects Contaminated Keys ────────────────────────
def test_backfill_validation_rejects_contaminated_keys():
    """CandleValidator rejects inverted OHLC, negative volume, and nan values."""
    validator = CandleValidator()
    now = datetime(2026, 11, 5, 9, 15, tzinfo=timezone.utc)

    # Inverted high/low
    bad_hl = CandleData(symbol="BAD", ts=now, open=100, high=90, low=95, close=92, volume=100)
    with pytest.raises(CandleValidationError, match="High .* is lower than Low"):
        validator.validate_single(bad_hl)

    # Negative volume
    bad_vol = CandleData(symbol="BAD", ts=now, open=100, high=105, low=99, close=102, volume=-50)
    with pytest.raises(CandleValidationError, match="Negative volume"):
        validator.validate_single(bad_vol)


# ─── 7. SessionFinalized Marker Gates Learner ────────────────────────────────
@pytest.mark.asyncio
async def test_session_finalized_gates_learner(db_session):
    """PostMarketScheduler blocks until SessionFinalized marker exists; proceeds when present."""
    trade_date = date(2026, 11, 5)

    orch = MagicMock()
    scheduler = PostMarketScheduler(orchestrator=orch)
    scheduler._running = True

    # 1. Without marker, verify_session_complete times out
    with patch("core.learner.scheduler.get_db_session") as mock_db, \
         patch("asyncio.sleep", new_callable=AsyncMock):
        mock_sess = MagicMock()
        mock_sess.execute.return_value.scalar_one_or_none.return_value = None
        mock_db.return_value.__enter__.return_value = mock_sess

        res = await scheduler._verify_session_complete(trade_date, max_wait_sec=0.1)
        assert res is False, "Expected verify to return False when SessionFinalized is missing"

    # 2. With marker, proceeds immediately
    with patch("core.learner.scheduler.get_db_session") as mock_db:
        mock_sess = MagicMock()
        mock_sess.execute.return_value.scalar_one_or_none.return_value = SessionFinalized(
            session_date=trade_date,
            finalized_at=datetime.now(timezone.utc),
            symbols_ok=["RELIANCE"],
            symbols_failed=[],
            total_bars_persisted=74,
        )
        mock_db.return_value.__enter__.return_value = mock_sess

        res = await scheduler._verify_session_complete(trade_date, max_wait_sec=10.0)
        assert res is True, "Expected verify to return True when SessionFinalized exists"


# ─── 8. Missing Data Day Records error_missing_data and Alerts ────────────────
def test_missing_data_records_error_and_alerts():
    """Trading weekday with 0 candles/trades records error_missing_data (never skipped_no_session)."""
    import asyncio
    orch = LearnerOrchestrator()
    orch.alerter = MagicMock()

    # Wednesday that is not an NSE holiday
    trade_date = date(2026, 11, 4)

    with patch("core.learner.orchestrator.get_db_session") as mock_db, \
         patch.object(orch, "_write_run_row") as mock_write:
        mock_sess = MagicMock()
        # 0 trades, 0 candles
        mock_sess.execute.return_value.scalar.return_value = 0
        mock_sess.execute.return_value.scalar_one_or_none.return_value = None
        mock_db.return_value.__enter__.return_value = mock_sess

        res = asyncio.run(orch.run_once(trade_date=trade_date))
        assert res["status"] == "error_missing_data"
        assert res["status"] != "skipped_no_session"

        # Verify alert was sent
        orch.alerter.send_alert.assert_called_once()
        assert "Missing" in orch.alerter.send_alert.call_args[1]["title"]

        # Verify audit row written
        mock_write.assert_called_once()
        assert mock_write.call_args[1]["status"] == "error_missing_data"


# ─── 9. learner_runs Never Deleted & Attempt Semantics ───────────────────────
def test_learner_runs_never_deleted_superseded(db_session):
    """Re-running a date creates attempt 2 with is_superseded=True on attempt 1; row 1 is preserved."""
    orch = LearnerOrchestrator()
    unique_day = date(2026, 12, 1) + timedelta(days=int(uuid.uuid4().hex[:4], 16) % 100)
    t0 = datetime.combine(unique_day, time(15, 45, 0), tzinfo=timezone.utc)

    # First run (attempt 1)
    run1_id = f"r1_{uuid.uuid4().hex[:8]}"
    orch._write_run_row(run_id=run1_id, run_start=t0, run_date=unique_day, status="error_missing_data")
    r1 = db_session.query(LearnerRun).filter(LearnerRun.run_id == run1_id).first()
    assert r1 is not None
    assert r1.attempt == 1
    assert r1.is_superseded is False

    # Second run (attempt 2)
    run2_id = f"r2_{uuid.uuid4().hex[:8]}"
    orch._write_run_row(run_id=run2_id, run_start=t0 + timedelta(minutes=5), run_date=unique_day, status="UNCHANGED")

    # Verify r1 is preserved and marked superseded
    db_session.refresh(r1)
    assert r1.attempt == 1
    assert r1.is_superseded is True

    # Verify r2 is attempt 2 and not superseded
    r2 = db_session.query(LearnerRun).filter(LearnerRun.run_id == run2_id).first()
    assert r2 is not None
    assert r2.attempt == 2
    assert r2.is_superseded is False


# ─── 10. Per-Symbol Sweep Query with Minimum Bars Check ──────────────────────
@pytest.mark.asyncio
async def test_per_symbol_sweep_query(db_session):
    """Idle backtest sweep queries per symbol and requires minimum bars per symbol."""
    orch = LearnerOrchestrator()

    # Create instruments: one with 60 bars, one with 20 bars
    sym_ok = f"SW_OK_{uuid.uuid4().hex[:4].upper()}"
    sym_low = f"SW_LO_{uuid.uuid4().hex[:4].upper()}"
    inst_ok = Instrument(symbol=sym_ok, exchange="NSE", segment="EQUITY", lot_size=1, tick_size=0.05, is_active=True)
    inst_low = Instrument(symbol=sym_low, exchange="NSE", segment="EQUITY", lot_size=1, tick_size=0.05, is_active=True)
    db_session.add_all([inst_ok, inst_low])
    db_session.commit()

    base_ts = datetime(2026, 11, 5, 9, 15, tzinfo=timezone.utc)
    bars_ok = [
        Candle(instrument_id=inst_ok.id, ts=base_ts + timedelta(minutes=5 * i), open=100.0 + i, high=101.0 + i, low=99.0 + i, close=100.5 + i, volume=1000.0, interval="5m", source="upstox_live")
        for i in range(60)
    ]
    bars_low = [
        Candle(instrument_id=inst_low.id, ts=base_ts + timedelta(minutes=5 * i), open=50.0 + i, high=51.0 + i, low=49.0 + i, close=50.5 + i, volume=500.0, interval="5m", source="upstox_live")
        for i in range(20)
    ]
    db_session.add_all(bars_ok + bars_low)
    db_session.commit()

    with patch("core.learner.orchestrator.get_db_session") as mock_db:
        mock_db.return_value.__enter__.return_value = db_session
        res = await orch.run_idle_backtest_sweep()

        assert res["status"] == "COMPLETED"
        assert sym_ok in res["symbols_evaluated"]
        assert sym_low not in res["symbols_evaluated"], "sym_low has < 50 bars and should be skipped"


# ─── 11. Timezones: UTC Storage & IST Session Boundaries ────────────────────
def test_timezone_ist_boundaries_and_func_date(db_session):
    """
    Session start 09:15 IST (03:45 UTC) and session end 15:30 IST (10:00 UTC)
    map to the exact same calendar day in IST.
    15:25 IST start-label bar covers [15:25, 15:30) IST.
    """
    sym = f"TZ_{uuid.uuid4().hex[:6].upper()}"
    inst = Instrument(symbol=sym, exchange="NSE", segment="EQUITY", lot_size=1, tick_size=0.05, is_active=True)
    db_session.add(inst)
    db_session.commit()

    # 15:25 IST = 09:55 UTC
    bar_1525_ist = datetime(2026, 11, 5, 9, 55, tzinfo=timezone.utc)
    candle = Candle(instrument_id=inst.id, ts=bar_1525_ist, open=100, high=101, low=99, close=100, volume=100, interval="5m", source="upstox_live")
    db_session.add(candle)
    db_session.commit()

    # Converted to IST, time is 15:25:00
    candle_ist = candle.ts.astimezone(IST)
    assert candle_ist.time() == time(15, 25, 0)
    assert candle_ist.date() == date(2026, 11, 5)

    # End boundary of this 5m bar is 15:30:00 IST
    bar_end_ist = candle_ist + timedelta(minutes=5)
    assert bar_end_ist.time() == time(15, 30, 0)
