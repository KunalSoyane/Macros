"""tests/test_phase4g_tier3.py — Phase 4g Tier 3 tests (daily-bar spike guard)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from core.data.validator import CandleData, CandleValidationError, CandleValidator


def test_daily_bar_spike_guard_accepts_yesbank_and_olaelec_with_volume():
    """Item 15: YESBANK 20.80% and OLAELEC 20.07% daily bars with volume > 0 are accepted under 25% limit."""
    v = CandleValidator()  # default max_single=0.20, max_daily=0.25 from settings
    yesbank = CandleData(
        symbol="YESBANK",
        ts=datetime(2026, 10, 15, 3, 45, tzinfo=timezone.utc),
        open=20.00,
        high=24.16,
        low=20.00,
        close=23.50,
        volume=15_000_000.0,
        interval="day",
    )
    olaelec = CandleData(
        symbol="OLAELEC",
        ts=datetime(2026, 10, 27, 3, 45, tzinfo=timezone.utc),
        open=100.00,
        high=120.07,
        low=100.00,
        close=118.50,
        volume=8_500_000.0,
        interval="day",
    )
    v.validate_single(yesbank)
    v.validate_single(olaelec)


def test_daily_bar_spike_guard_rejects_zero_volume_or_above_configured_limit():
    """Daily bar >20% with zero volume or >25% is still rejected; intraday >20% still rejected."""
    v = CandleValidator(max_single_candle_pct_change=0.20, max_daily_candle_pct_change=0.25)

    # Zero volume > 20% -> rejected
    zero_vol = CandleData(
        symbol="YESBANK",
        ts=datetime(2026, 10, 15, 3, 45, tzinfo=timezone.utc),
        open=20.00,
        high=24.16,
        low=20.00,
        close=23.50,
        volume=0.0,
        interval="day",
    )
    with pytest.raises(CandleValidationError):
        v.validate_single(zero_vol)

    # > 25% -> rejected
    extreme = CandleData(
        symbol="YESBANK",
        ts=datetime(2026, 10, 15, 3, 45, tzinfo=timezone.utc),
        open=20.00,
        high=26.00,
        low=20.00,
        close=25.00,
        volume=1_000_000.0,
        interval="day",
    )
    with pytest.raises(CandleValidationError):
        v.validate_single(extreme)

    # Intraday 5m > 20% -> rejected
    intraday = CandleData(
        symbol="YESBANK",
        ts=datetime(2026, 10, 15, 4, 0, tzinfo=timezone.utc),
        open=20.00,
        high=24.16,
        low=20.00,
        close=23.50,
        volume=500_000.0,
        interval="5m",
    )
    with pytest.raises(CandleValidationError):
        v.validate_single(intraday)
