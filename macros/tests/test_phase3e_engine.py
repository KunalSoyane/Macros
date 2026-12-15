"""
tests/test_phase3e_engine.py — Phase 3e Regression Tests for Engine Bug & 50% Failure Guard.

1. Test for today_highs/prior_close/daily_h/tf initialization fix:
   Verifies that in dev mode, both equity and crypto branches initialize all feature variables
   so that compute_snapshot is reached with defined inputs without UnboundLocalError.
2. Test for >50% symbol failure guard:
   Verifies that if >50% of scanned symbols fail data fetch or compute_snapshot,
   run_cycle() marks the cycle FAILED, increments macros:health:core:consecutive_failures in Redis,
   and logs an ERROR.
"""

from __future__ import annotations

import datetime
from unittest.mock import MagicMock, patch

import pytest

from config import settings
from core.analysis.indicators import DonchianBand, TechnicalSnapshot
from core.engine import TradingEngine
from core.strategies.mean_reversion import MeanReversionStrategy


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


@pytest.fixture
def mock_engine():
    """Create a lightweight mock TradingEngine without connecting to network/db."""
    engine = TradingEngine.__new__(TradingEngine)
    engine.r = MagicMock()
    engine.r.get.return_value = None
    engine.r.exists.return_value = 0
    engine.alerter = MagicMock()
    engine.kronos_client = MagicMock()
    engine.kronos_client.is_enabled = False
    engine.kronos_client.is_circuit_open.return_value = False
    engine.kronos_client.service_url = "http://mock-kronos:8000"
    engine.kronos_client.get_prediction.return_value = None

    engine.regime_classifier = MagicMock()
    mock_regime = MagicMock()
    mock_regime.regime_label = "CHOPPY_RANGE"
    mock_regime.volatility_regime = "NORMAL_VOL"
    mock_regime.trend_regime = "RANGING"
    engine.regime_classifier.classify.return_value = mock_regime

    engine.strategies = [MeanReversionStrategy(equity=10000.0)]
    engine.allocator = MagicMock()
    engine.allocator.config = MagicMock()
    engine.enricher = MagicMock()
    engine.risk_guard = MagicMock()
    engine.broker = MagicMock()
    engine.coindcx_client = MagicMock()
    engine.upstox_client = MagicMock()

    return engine


def test_dev_mode_equity_and_crypto_symbols_reach_compute_snapshot(mock_engine):
    """
    Regression test for engine bug:
    In dev mode, both equity (RELIANCE) and crypto (BTCUSDT) must initialize
    today_highs, prior_close, daily_h, etc., before reaching compute_snapshot().
    On pre-fix code, this raised UnboundLocalError: cannot access local variable 'today_highs'.
    """
    engine = mock_engine

    # Restrict universe candidates to 2 test symbols (1 equity, 1 crypto)
    test_universe = [
        {"symbol": "RELIANCE", "segment": "EQUITY", "sector": "ENERGY", "price": 2400.0},
        {"symbol": "BTCUSDT", "segment": "CRYPTO", "sector": "CRYPTO", "price": 90000.0},
    ]

    captured_snapshots: dict[str, dict] = {}

    def spy_compute_snapshot(symbol, highs, lows, closes, volumes, **kwargs):
        captured_snapshots[symbol] = {
            "highs": highs,
            "lows": lows,
            "closes": closes,
            "volumes": volumes,
            "kwargs": kwargs,
        }
        last_close = closes[-1] if closes else 100.0
        return TechnicalSnapshot(
            symbol=symbol,
            last_close=last_close,
            ema_9=last_close,
            ema_21=last_close,
            ema_50=last_close,
            rsi_14=50.0,
            atr_14=last_close * 0.01,
            atr_pct=1.0,
            vwap=last_close,
            donchian=DonchianBand(upper=last_close+10, lower=last_close-10, mid=last_close),
        )

    with (
        _FrozenPatch(settings, "MACROS_ENV", "dev"),
        _FrozenPatch(settings, "CRYPTO_ENABLED", True),
        _FrozenPatch(settings, "USDINR_RATE", 83.50),
        _FrozenPatch(settings, "ENTRY_CUTOFF_IST", "23:59"),
        patch("core.engine.build_universe", return_value=test_universe),
        patch("core.engine.compute_snapshot", side_effect=spy_compute_snapshot),
        patch.object(engine, "_is_market_open", return_value=True),
        patch.object(engine, "fetch_live_news", return_value=[]),
        patch.object(engine, "refresh_strategies_from_db", return_value=None),
        patch.object(engine, "seed_instruments", return_value=None),
        patch.object(engine, "_record_equity_snapshot", return_value=None),
        patch.object(engine, "_get_current_equity", return_value=10000.0),
    ):
        cycle_res = engine.run_cycle()

    # Both symbols must have been captured by compute_snapshot without UnboundLocalError
    assert "RELIANCE" in captured_snapshots, "RELIANCE (equity) must reach compute_snapshot"
    assert "BTCUSDT" in captured_snapshots, "BTCUSDT (crypto) must reach compute_snapshot"

    # Verify input kwargs were defined and passed
    rel_kwargs = captured_snapshots["RELIANCE"]["kwargs"]
    assert "opens" in rel_kwargs
    assert "today_highs" in rel_kwargs
    assert "prior_close" in rel_kwargs
    assert "daily_highs" in rel_kwargs

    btc_kwargs = captured_snapshots["BTCUSDT"]["kwargs"]
    assert "opens" in btc_kwargs
    assert btc_kwargs.get("today_highs") is None
    assert btc_kwargs.get("session_opens_at_0915") is True

    assert "cycle_id" in cycle_res
    assert cycle_res.get("status") != "FAILED"


def test_fifty_percent_symbol_failure_guard_marks_cycle_failed(mock_engine, caplog):
    """
    Item 6 Guard: If >50% of symbols fail compute_snapshot or data fetch in a cycle,
    mark the cycle FAILED, increment macros:health:core:consecutive_failures, and log ERROR.
    """
    import logging
    caplog.set_level(logging.ERROR)

    engine = mock_engine

    # 4 symbols in universe: 3 fail compute_snapshot (75% failure rate > 50%)
    test_universe = [
        {"symbol": "FAIL1", "segment": "EQUITY", "sector": "TECH", "price": 100.0},
        {"symbol": "FAIL2", "segment": "EQUITY", "sector": "TECH", "price": 100.0},
        {"symbol": "FAIL3", "segment": "EQUITY", "sector": "TECH", "price": 100.0},
        {"symbol": "PASS1", "segment": "EQUITY", "sector": "TECH", "price": 100.0},
    ]

    def failing_compute_snapshot(symbol, highs, lows, closes, volumes, **kwargs):
        if symbol.startswith("FAIL"):
            raise ValueError(f"Corrupt bar data for {symbol}")
        last_close = closes[-1] if closes else 100.0
        return TechnicalSnapshot(
            symbol=symbol,
            last_close=last_close,
            ema_9=last_close,
            ema_21=last_close,
            ema_50=last_close,
            rsi_14=50.0,
            atr_14=last_close * 0.01,
            atr_pct=1.0,
            vwap=last_close,
            donchian=DonchianBand(upper=last_close+10, lower=last_close-10, mid=last_close),
        )

    with (
        _FrozenPatch(settings, "MACROS_ENV", "dev"),
        _FrozenPatch(settings, "ENTRY_CUTOFF_IST", "23:59"),
        patch("core.engine.build_universe", return_value=test_universe),
        patch("core.engine.compute_snapshot", side_effect=failing_compute_snapshot),
        patch.object(engine, "_is_market_open", return_value=True),
        patch.object(engine, "fetch_live_news", return_value=[]),
        patch.object(engine, "refresh_strategies_from_db", return_value=None),
        patch.object(engine, "seed_instruments", return_value=None),
        patch.object(engine, "_record_equity_snapshot", return_value=None),
        patch.object(engine, "_get_current_equity", return_value=10000.0),
    ):
        cycle_res = engine.run_cycle()

    # Must be marked FAILED
    assert cycle_res["status"] == "FAILED"
    assert "Over 50% of symbols failed" in cycle_res["reason"]

    # Must have incremented macros:health:core:consecutive_failures in Redis
    engine.r.incr.assert_any_call("macros:health:core:consecutive_failures")

    # Must have logged an ERROR
    error_logs = [record for record in caplog.records if record.levelno == logging.ERROR]
    assert any("Over 50% of symbols failed" in rec.message for rec in error_logs)
