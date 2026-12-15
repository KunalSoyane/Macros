"""
core/data/resampler.py — Resamples 1-minute OHLCV candles to timeframe-aligned candles (5m / 15m).

Origin-anchored to 09:15 IST session open for NSE equities.
Excludes in-progress bars to ensure signals are computed only on completed candles.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from core.data.validator import CandleData

IST = timezone(timedelta(hours=5, minutes=30))


def align_timestamp_to_interval(ts: datetime, interval_minutes: int = 5) -> datetime:
    """Floor timestamp to the nearest interval_minutes boundary."""
    minute = (ts.minute // interval_minutes) * interval_minutes
    return ts.replace(minute=minute, second=0, microsecond=0)


def align_timestamp_to_session_origin(
    ts: datetime,
    interval_minutes: int = 5,
    session_start_hour: int = 9,
    session_start_minute: int = 15,
) -> datetime:
    """
    Align timestamp to interval anchored to session origin (default 09:15 IST).
    For equities: 09:15-09:29 -> 09:15 for 15m; 09:15-09:19 -> 09:15 for 5m.
    """
    orig_tz = ts.tzinfo or timezone.utc
    ts_ist = ts.astimezone(IST)

    total_min = ts_ist.hour * 60 + ts_ist.minute
    session_min = session_start_hour * 60 + session_start_minute

    if total_min >= session_min:
        diff = total_min - session_min
        bucket_idx = diff // interval_minutes
        aligned_min = session_min + (bucket_idx * interval_minutes)
        aligned_ist = ts_ist.replace(
            hour=aligned_min // 60,
            minute=aligned_min % 60,
            second=0,
            microsecond=0,
        )
    else:
        # Pre-market or midnight alignment
        aligned_minute = (ts_ist.minute // interval_minutes) * interval_minutes
        aligned_ist = ts_ist.replace(minute=aligned_minute, second=0, microsecond=0)

    return aligned_ist.astimezone(orig_tz)


def resample_1m_to_timeframe(
    candles_1m: list[CandleData],
    timeframe: str = "5m",
    exclude_in_progress: bool = True,
    now: datetime | None = None,
) -> list[CandleData]:
    """
    Aggregate ordered list of 1-minute CandleData into target timeframe (e.g. '5m' or '15m').
    - Open: Open of first 1m bar
    - High: Max of all 1m highs
    - Low: Min of all 1m lows
    - Close: Close of last 1m bar
    - Volume: Sum of all 1m volumes
    """
    if not candles_1m:
        return []

    interval_minutes = 15 if timeframe in ("15m", "15min") else 5
    tf_str = "15m" if interval_minutes == 15 else "5m"

    cutoff_now = now or datetime.now(timezone.utc)
    in_progress_minute = cutoff_now.replace(second=0, microsecond=0)

    # Filter out current in-progress 1m bar if specified
    valid_bars: list[CandleData] = []
    for c in candles_1m:
        c_ts = c.ts if c.ts.tzinfo else c.ts.replace(tzinfo=timezone.utc)
        if exclude_in_progress and c_ts >= in_progress_minute:
            continue
        valid_bars.append(c)

    if not valid_bars:
        return []

    # Sort chronologically ascending
    valid_bars.sort(key=lambda x: x.ts)

    # Group by session-aligned timestamp
    groups: dict[datetime, list[CandleData]] = defaultdict(list)
    for c in valid_bars:
        c_ts = c.ts if c.ts.tzinfo else c.ts.replace(tzinfo=timezone.utc)
        aligned_ts = align_timestamp_to_session_origin(c_ts, interval_minutes=interval_minutes)
        groups[aligned_ts].append(c)

    resampled: list[CandleData] = []
    symbol = valid_bars[0].symbol
    source = valid_bars[0].source

    for aligned_ts in sorted(groups.keys()):
        bars = groups[aligned_ts]
        # If exclude_in_progress is True, verify bucket is completed
        bucket_end = aligned_ts + timedelta(minutes=interval_minutes)
        if exclude_in_progress and bucket_end > cutoff_now:
            # Bar is still in progress
            continue

        resampled.append(
            CandleData(
                symbol=symbol,
                ts=aligned_ts,
                open=bars[0].open,
                high=max(b.high for b in bars),
                low=min(b.low for b in bars),
                close=bars[-1].close,
                volume=sum(b.volume for b in bars),
                interval=tf_str,
                source=source,
            )
        )

    return resampled


def resample_1m_to_5m(candles_1m: list[CandleData]) -> list[CandleData]:
    """Backward-compatible helper for 5-minute resampling."""
    return resample_1m_to_timeframe(candles_1m, timeframe="5m", exclude_in_progress=False)
