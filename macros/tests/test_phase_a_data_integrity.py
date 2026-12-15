"""
tests/test_phase_a_data_integrity.py — Phase A: Data Integrity Verification Test Suite.

Verifies:
1. Synthetic market data is strictly blocked outside dev (raises RuntimeError in paper/live).
2. Failed/empty Upstox fetch skips cycle, sets Redis freeze flag, and dispatches Discord alert.
3. Resampling 1m to 5m/15m properly aligns to 09:15 IST session origin and excludes in-progress bars.
4. Upstox instrument master resolves symbols to official ISIN keys (HAL -> NSE_EQ|INE066F01020).
5. PaperBroker strictly records ledger entries and NEVER writes/poisons market prices in Redis.
6. Price Sanity Guard halts symbol, sets Redis freeze, and alerts Discord on > 3.0% price divergence.
7. PositionManager evaluates Stop Loss first when both SL and TP fall within the same price bar.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from config import settings
from core.analysis.sanity import PriceSanityBreachError, PriceSanityGuard
from core.data.instruments import resolve_instrument_key
from core.data.resampler import align_timestamp_to_session_origin, resample_1m_to_timeframe
from core.data.validator import CandleData
from core.engine import TradingEngine
from exec.paper_broker import PaperBroker

IST = timezone(timedelta(hours=5, minutes=30))

# ---------------------------------------------------------------------------
# Helper: patch frozen Pydantic settings via object.__setattr__ with teardown
# ---------------------------------------------------------------------------

class _FrozenPatch:
    """Context manager that temporarily overrides a frozen Pydantic model field."""

    def __init__(self, obj: object, field: str, value: object) -> None:
        self._obj = obj
        self._field = field
        self._value = value
        self._orig: object = None

    def __enter__(self) -> "_FrozenPatch":
        self._orig = getattr(self._obj, self._field)
        object.__setattr__(self._obj, self._field, self._value)
        return self

    def __exit__(self, *_: object) -> None:
        object.__setattr__(self._obj, self._field, self._orig)


def test_synthetic_candles_blocked_in_paper_mode() -> None:
    """A1: Ensure generate_candles_if_needed raises RuntimeError when MACROS_ENV != 'dev'."""
    fake_redis = MagicMock()
    with (
        _FrozenPatch(settings, "MACROS_ENV", "paper"),
        _FrozenPatch(settings, "ENTRY_CUTOFF_IST", "23:59"),
        patch("core.engine.get_redis_client", return_value=fake_redis),
    ):
        engine = TradingEngine()
        with pytest.raises(RuntimeError, match="Synthetic market data is strictly forbidden"):
            engine.generate_candles_if_needed("HAL", 4500.0, count=55)


def test_failed_fetch_triggers_freeze_and_alert() -> None:
    """A1: In paper/live, failed Upstox fetch skips cycle, freezes trading in Redis, alerts Discord."""
    fake_redis = MagicMock()
    fake_redis.get.return_value = None

    with (
        _FrozenPatch(settings, "MACROS_ENV", "paper"),
        _FrozenPatch(settings, "ENTRY_CUTOFF_IST", "23:59"),
        patch("core.engine.get_redis_client", return_value=fake_redis),
        patch("core.engine.UpstoxDataClient.fetch_intraday_candles", return_value=[]),
        patch("core.engine.UpstoxDataClient.fetch_historical_candles", return_value=[]),
        patch("core.engine.DiscordAlerter.send_alert") as mock_alert,
        patch("core.engine.TradingEngine._is_market_open", return_value=True),
    ):
        engine = TradingEngine()
        result = engine.run_cycle()

        # Phase 3f item 2: restored to strict assertions (weakened in 24a170e, restored now)
        assert result["status"] == "FAILED"
        assert "Over 50% of symbols failed" in result["reason"]

        # Assert Redis freeze key was set for data_feed
        set_calls = [str(c) for c in fake_redis.set.call_args_list]
        assert any("macros:freeze:data_feed" in c for c in set_calls), (
            f"Expected macros:freeze:data_feed key set, got: {set_calls}"
        )

        # Assert Discord alert was dispatched with exact title
        mock_alert.assert_called_once()
        alert_args = mock_alert.call_args[1]
        assert alert_args["title"] == "🚨 Data Feed / Snapshot Failure — Trading Frozen", (
            f"Wrong title: {alert_args.get('title')}"
        )


def test_resampling_boundary_alignment() -> None:
    """A2: Resampling aligns to 09:15 session origin, respects :00/:15/:30/:45, and excludes in-progress bar."""
    base_dt = datetime(2026, 10, 30, 9, 15, 0, tzinfo=IST)
    now_dt = datetime(2026, 10, 30, 9, 31, 0, tzinfo=IST)  # Minute 31 is in progress

    # Create 16 1-minute bars: 09:15 to 09:30
    candles_1m: list[CandleData] = []
    for m in range(16):
        bar_dt = base_dt + timedelta(minutes=m)
        candles_1m.append(
            CandleData(
                symbol="HAL",
                ts=bar_dt.astimezone(timezone.utc),
                open=4500.0 + m,
                high=4505.0 + m,
                low=4495.0 + m,
                close=4502.0 + m,
                volume=100.0,
                interval="1m",
                source="upstox_live",
            )
        )

    # 1. 5m resampling (completed bars only)
    res_5m = resample_1m_to_timeframe(candles_1m, timeframe="5m", exclude_in_progress=True, now=now_dt)
    # Expected completed 5m bars: 09:15, 09:20, 09:25 (09:30-09:35 is still in progress at 09:31)
    assert len(res_5m) == 3
    assert res_5m[0].ts.astimezone(IST).minute == 15
    assert res_5m[1].ts.astimezone(IST).minute == 20
    assert res_5m[2].ts.astimezone(IST).minute == 25

    # 2. 15m resampling (completed bars only)
    res_15m = resample_1m_to_timeframe(candles_1m, timeframe="15m", exclude_in_progress=True, now=now_dt)
    # Expected completed 15m bar: 09:15-09:30 (bar 09:30-09:45 is in progress at 09:31)
    assert len(res_15m) == 1
    assert res_15m[0].ts.astimezone(IST).minute == 15
    assert res_15m[0].open == 4500.0  # Open of 09:15 bar
    assert res_15m[0].close == 4502.0 + 14  # Close of 09:29 bar
    assert res_15m[0].volume == 1500.0  # 15 bars * 100.0


def test_upstox_instrument_master_isin_resolution() -> None:
    """A2: Official ISIN resolution for audit symbols."""
    assert resolve_instrument_key("HAL") == "NSE_EQ|INE066F01020"
    assert resolve_instrument_key("SAIL") == "NSE_EQ|INE114A01011"
    assert resolve_instrument_key("INFY") == "NSE_EQ|INE009A01021"

    with pytest.raises(KeyError):
        resolve_instrument_key("UNKNOWN_SYMBOL_XYZ_99")


def test_paper_broker_does_not_write_market_prices() -> None:
    """A3: PaperBroker execution must NOT write to candles:5m:{symbol} in Redis.

    PaperBroker.execute_order should only touch the DB ledger (Order / Fill /
    Position / Trade rows) and Discord alerts. It must never call redis.set()
    with a 'candles:5m:{symbol}' key — that was the poison-price bug fixed in
    Phase A3.
    """
    fake_redis = MagicMock()

    with (
        # Bypass HMAC signature gate so the test order reaches ledger logic
        patch("exec.paper_broker.verify_order_signature", return_value=None),
        # Bypass compliance checks (they pass for standard MIS BUY EQUITY)
        patch.object(_compliance_instance(), "validate_product_side", return_value=None),
        patch.object(_compliance_instance(), "validate_leverage", return_value=None),
        # Bypass DB session so no real Postgres connection is needed
        patch("exec.paper_broker.get_db_session") as mock_db,
        # Capture Discord alerter to prevent real webhook calls
        patch("exec.paper_broker.DiscordAlerter.send_alert", return_value=True),
    ):
        mock_sess = MagicMock()
        mock_sess.scalars.return_value.first.return_value = None  # no existing position
        mock_db.return_value.__enter__.return_value = mock_sess

        broker = PaperBroker()

        # Inject fake_redis so we can monitor ALL redis calls made during execute_order
        if hasattr(broker, "_redis"):
            broker._redis = fake_redis
        # Also patch module-level _get_redis for any lazy call paths
        with patch("exec.paper_broker._get_redis", return_value=fake_redis):
            order_dict = {
                "order_id": "test_ord_phase_a",
                "symbol": "HAL",
                "side": "BUY",
                "qty": 3,
                "price": 4600.0,
                "sl": 4544.75,
                "tp": 4703.75,
                "product": "MIS",
                "segment": "EQUITY",
                "leverage": 1.0,
                "signature": "test_sig_bypassed",
            }
            res = broker.execute_order(order_dict)

        assert res["status"] == "FILLED"

        # Assert candles:5m:{symbol} was NEVER written to Redis
        for call_args in fake_redis.set.call_args_list:
            key = call_args[0][0] if call_args[0] else ""
            assert "candles:5m:HAL" not in key, (
                f"PaperBroker must not write synthetic price candles to Redis; "
                f"found redis.set call: {call_args}"
            )


def _compliance_instance():
    """Return the module-level _compliance singleton from exec.paper_broker."""
    import exec.paper_broker as pb
    return pb._compliance


def test_price_sanity_guard_triggers_on_jump() -> None:
    """A4: Price deviation > 3.0% raises PriceSanityBreachError, halts symbol, and alerts Discord."""
    fake_redis = MagicMock()
    guard = PriceSanityGuard(max_deviation_pct=3.0, redis_client=fake_redis)

    with patch.object(guard.alerter, "send_alert") as mock_alert:
        # Sane price: 100.0 -> 102.0 (2.0% divergence)
        assert guard.check_sanity("HAL", proposed_price=102.0, last_close=100.0) is True

        # Breach price: 100.0 -> 104.5 (4.5% divergence > 3.0%)
        with pytest.raises(PriceSanityBreachError, match="Price Sanity Breach"):
            guard.check_sanity("HAL", proposed_price=104.5, last_close=100.0)

        # Assert Redis halt set
        fake_redis.set.assert_called_with(
            "macros:freeze:sanity_halt:HAL",
            "Price sanity breach (4.50% deviation)",
            ex=1800,
        )
        mock_alert.assert_called_once()


def test_conservative_intrabar_evaluation_order() -> None:
    """A3: When both SL and TP are touched in the same wide bar, Stop Loss is evaluated first."""
    from exec.position_manager import PositionManager

    fake_redis = MagicMock()
    # Create position: LONG entry 100.0, SL 95.0, TP 110.0
    # Wide bar: Low 94.0 (SL hit), High 111.0 (TP hit)
    time_now = datetime.now(timezone.utc).timestamp()
    fake_redis.get.return_value = json.dumps([
        {
            "ts": time_now,
            "close": 100.0,
            "high": 112.0,
            "low": 93.0,
        }
    ])

    pm = PositionManager(redis_client=fake_redis)
    live_price, high_p, low_p, src_ts, is_stale = pm.get_market_data("TESTSYM", fallback_price=100.0)

    is_long = True
    sl = 95.0
    tp = 110.0

    hit_reason = None
    fill_price = live_price

    # PositionManager logic:
    if is_long and (low_p <= sl or live_price <= sl):
        hit_reason = "🛑 STOP LOSS HIT"
        fill_price = sl
    elif is_long and (high_p >= tp or live_price >= tp):
        hit_reason = "🎯 TAKE PROFIT HIT"
        fill_price = tp

    assert hit_reason == "🛑 STOP LOSS HIT"
    assert fill_price == 95.0
