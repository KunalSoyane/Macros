"""
core/data/resampler.py — Resamples 1-minute OHLCV candles to 5-minute boundary-aligned candles.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import math

from core.data.validator import CandleData


def align_timestamp_to_interval(ts: datetime, interval_minutes: int = 5) -> datetime:
    """Floor timestamp to the nearest interval_minutes boundary."""
    minute = (ts.minute // interval_minutes) * interval_minutes
    return ts.replace(minute=minute, second=0, microsecond=0)


def resample_1m_to_5m(candles_1m: list[CandleData]) -> list[CandleData]:
    """
    Aggregate an ordered list of 1-minute CandleData into 5-minute CandleData.
    - Open: Open of the first 1m bar
    - High: Max of all 1m highs
    - Low: Min of all 1m lows
    - Close: Close of the last 1m bar
    - Volume: Sum of all 1m volumes
    """
    if not candles_1m:
        return []

    # Group by aligned 5-minute timestamp
    groups: dict[datetime, list[CandleData]] = defaultdict(list)
    for c in sorted(candles_1m, key=lambda x: x.ts):
        aligned_ts = align_timestamp_to_interval(c.ts, interval_minutes=5)
        groups[aligned_ts].append(c)

    resampled: list[CandleData] = []
    symbol = candles_1m[0].symbol
    source = candles_1m[0].source

    for aligned_ts in sorted(groups.keys()):
        bars = groups[aligned_ts]
        resampled.append(
            CandleData(
                symbol=symbol,
                ts=aligned_ts,
                open=bars[0].open,
                high=max(b.high for b in bars),
                low=min(b.low for b in bars),
                close=bars[-1].close,
                volume=sum(b.volume for b in bars),
                interval="5m",
                source=source,
            )
        )

    return resampled
