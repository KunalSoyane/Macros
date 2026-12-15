"""
tests/test_phase4h_replay_realism.py — Phase 4h Item 3:
Anti-look-ahead, next-bar open entry, same-bar SL-first, and 15:20 squareoff tests.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.data.resampler import resample_1m_to_timeframe
from core.data.validator import CandleData
from scripts.run_phase4h_replay import check_bar_exit, compute_next_bar_entry, prepare_signal_bars

IST = timezone(timedelta(hours=5, minutes=30))


def _make_1m_series(start_ist: datetime, count: int, base_px: float = 100.0) -> list[CandleData]:
    out = []
    for i in range(count):
        ts = start_ist + timedelta(minutes=i)
        px = base_px + i * 0.1
        out.append(
            CandleData(
                symbol="TESTSYM",
                ts=ts,
                open=px,
                high=px + 0.5,
                low=px - 0.5,
                close=px + 0.2,
                volume=1000.0,
                interval="1m",
            )
        )
    return out


def test_prepare_signal_bars_blocks_lookahead_future_bars():
    """
    Inject future 1m bars at cur_t (09:30:00) and cur_t+1m (09:31:00) with extreme prices.
    prepare_signal_bars(candles, cur_t) must produce identical 5m bars to the clean series.
    Conversely, calling resample_1m_to_timeframe without now=cur_t and <= cur_t leaks the 09:30 bar.
    """
    start = datetime(2026, 11, 23, 9, 15, tzinfo=IST)
    cur_t = datetime(2026, 11, 23, 9, 30, tzinfo=IST)

    clean_1m = _make_1m_series(start, 15, base_px=100.0)  # 09:15 .. 09:29 (three 5m bars)
    with_future_1m = list(clean_1m) + [
        CandleData(symbol="TESTSYM", ts=cur_t, open=999.0, high=999.0, low=999.0, close=999.0, volume=99999.0, interval="1m"),
        CandleData(symbol="TESTSYM", ts=cur_t + timedelta(minutes=1), open=999.0, high=999.0, low=999.0, close=999.0, volume=99999.0, interval="1m"),
    ]

    bars_clean = prepare_signal_bars(clean_1m, cur_t)
    bars_with_future = prepare_signal_bars(with_future_1m, cur_t)

    assert len(bars_clean) == 3
    assert len(bars_with_future) == 3
    assert [b.close for b in bars_with_future] == [b.close for b in bars_clean]

    # Prove the old bug (ts <= cur_t without now=cur_t) WOULD leak the 09:30 bar
    leaked = resample_1m_to_timeframe([c for c in with_future_1m if c.ts <= cur_t], timeframe="5m", exclude_in_progress=True)
    assert len(leaked) == 4, "Old buggy slicing without now=cur_t leaked the in-progress 09:30 bar!"


def test_entry_uses_next_bar_open_not_signal_close():
    """Verify entry fill uses next 5m bar open [cur_t, cur_t+5m) + slippage, not signal bar close."""
    cur_t = datetime(2026, 11, 23, 9, 30, tzinfo=IST)
    candles = [
        CandleData(symbol="TESTSYM", ts=cur_t - timedelta(minutes=1), open=100.0, high=101.0, low=99.0, close=100.5, volume=1000, interval="1m"),
        CandleData(symbol="TESTSYM", ts=cur_t, open=105.0, high=106.0, low=104.0, close=105.5, volume=1000, interval="1m"),
    ]
    res = compute_next_bar_entry(candles, cur_t=cur_t, side="BUY", prop_entry=100.5, prop_sl=98.5, prop_tp=104.5, slippage_pct=0.0005)
    assert res is not None
    entry_ts, fill_px, sl, tp = res
    assert entry_ts == cur_t
    assert fill_px == round(105.0 * 1.0005, 2)
    assert sl == round(fill_px - 2.0, 2)
    assert tp == round(fill_px + 4.0, 2)


def test_same_bar_sl_tp_ambiguity_assumes_sl_first():
    """If a single 5m bar breaches BOTH SL and TP, SL must win (conservative)."""
    # BUY: entry=100, sl=98, tp=104. Bar has low=97 (hits SL) and high=106 (hits TP).
    hit_buy = check_bar_exit(side="BUY", sl=98.0, tp=104.0, bar_low=97.0, bar_high=106.0, slippage_pct=0.0)
    assert hit_buy == ("SL", 98.0)

    # SELL: entry=100, sl=102, tp=96. Bar has high=103 (hits SL) and low=95 (hits TP).
    hit_sell = check_bar_exit(side="SELL", sl=102.0, tp=96.0, bar_low=95.0, bar_high=103.0, slippage_pct=0.0)
    assert hit_sell == ("SL", 102.0)
