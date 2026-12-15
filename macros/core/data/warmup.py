"""Prior-session warm-up bars, ordering, and session continuity checks."""

from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from sqlalchemy import select

from config import WARMUP_SESSIONS
from core.analysis.indicators import MIN_BARS_REQUIRED
from core.data.db import get_db_session
from core.data.models import Candle, Instrument
from core.data.resampler import resample_1m_to_timeframe
from core.data.validator import CandleData

IST = timezone(timedelta(hours=5, minutes=30))
_DEBUG_LOG = Path(__file__).resolve().parents[3] / "debug-fa314f.log"


class DataGapError(ValueError):
    """Concatenated bar series has a hole inside a session or a bad session join."""

    def __init__(self, symbol: str, detail: str) -> None:
        self.symbol = symbol
        self.detail = detail
        super().__init__(f"data_gap({symbol!r}): {detail}")


def _dbg(hypothesis_id: str, location: str, message: str, data: dict[str, Any]) -> None:
    # #region agent log
    try:
        with open(_DEBUG_LOG, "a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "sessionId": "fa314f",
                        "timestamp": int(time.time() * 1000),
                        "hypothesisId": hypothesis_id,
                        "location": location,
                        "message": message,
                        "data": data,
                    }
                )
                + "\n"
            )
    except Exception:
        pass
    # #endregion


def _ts(bar: Any) -> datetime:
    raw = bar.ts if hasattr(bar, "ts") else bar["ts"]
    if isinstance(raw, (int, float)):
        return datetime.fromtimestamp(raw, tz=timezone.utc)
    if raw.tzinfo is None:
        return raw.replace(tzinfo=timezone.utc)
    return raw


def ensure_oldest_first(candles: Sequence[Any]) -> list[Any]:
    """Normalize newest-first vs oldest-first in one place. Never mutates the input."""
    items = list(candles)
    if len(items) < 2:
        return items
    if _ts(items[0]) > _ts(items[-1]):
        items.reverse()
    return items


def session_date_ist(ts: datetime) -> date:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(IST).date()


def interval_minutes(timeframe: str) -> int:
    return 15 if timeframe in ("15m", "15min") else 5


def session_open_index_set(bars: Sequence[CandleData]) -> set[int]:
    """Indices whose IST session date differs from the previous bar (overnight join)."""
    idxs: set[int] = set()
    prev: date | None = None
    for i, bar in enumerate(bars):
        d = session_date_ist(bar.ts)
        if prev is not None and d != prev:
            idxs.add(i)
        prev = d
    return idxs


def is_session_open_bar(ts: datetime) -> bool:
    ist = ts.astimezone(IST) if ts.tzinfo else ts.replace(tzinfo=timezone.utc).astimezone(IST)
    return ist.hour == 9 and ist.minute == 15


def check_session_continuity(bars: Sequence[CandleData], tf_minutes: int, symbol: str) -> None:
    """No missing bars inside a session; session joins must be last-of-prev then 09:15 next."""
    ordered = ensure_oldest_first(list(bars))
    if len(ordered) < 2:
        if ordered and not is_session_open_bar(ordered[0].ts):
            raise DataGapError(symbol, "series does not start at session open 09:15 IST")
        return
    if not is_session_open_bar(ordered[0].ts):
        raise DataGapError(symbol, "series does not start at session open 09:15 IST")
    for i in range(1, len(ordered)):
        prev, curr = ordered[i - 1], ordered[i]
        prev_d = session_date_ist(prev.ts)
        curr_d = session_date_ist(curr.ts)
        delta_min = (_ts(curr) - _ts(prev)).total_seconds() / 60.0
        if prev_d == curr_d:
            if abs(delta_min - tf_minutes) > 0.01:
                raise DataGapError(
                    symbol,
                    f"missing bar inside session {prev_d.isoformat()} after {prev.ts.isoformat()}",
                )
        else:
            if not is_session_open_bar(curr.ts):
                raise DataGapError(
                    symbol,
                    "session join is not previous session last bar followed by next session 09:15",
                )


def select_warmup_sessions(
    candles_1m: Sequence[CandleData],
    now: datetime,
    n_sessions: int = WARMUP_SESSIONS,
) -> list[CandleData]:
    """Last N stored trading sessions (distinct IST dates in the data), excluding today."""
    ordered = ensure_oldest_first(list(candles_1m))
    today = session_date_ist(now)
    by_date: dict[date, list[CandleData]] = defaultdict(list)
    for c in ordered:
        d = session_date_ist(c.ts)
        if d >= today:
            continue
        by_date[d].append(c)
    chosen = sorted(by_date.keys(), reverse=True)[:n_sessions]
    chosen_asc = sorted(chosen)
    out: list[CandleData] = []
    for d in chosen_asc:
        out.extend(ensure_oldest_first(by_date[d]))
    _dbg(
        "H4",
        "warmup.py:select_warmup_sessions",
        "selected trading sessions",
        {"today": today.isoformat(), "sessions": [d.isoformat() for d in chosen_asc], "bars": len(out)},
    )
    return out


def load_stored_1m(symbol: str) -> list[CandleData]:
    """Load stored 1-minute candles for warm-up. Empty on DB errors (per-symbol)."""
    try:
        with get_db_session() as session:
            inst = session.scalars(select(Instrument).where(Instrument.symbol == symbol)).first()
            if not inst:
                return []
            rows = session.scalars(
                select(Candle)
                .where(
                    Candle.instrument_id == inst.id,
                    Candle.interval.in_(("1m", "1minute")),
                )
                .order_by(Candle.ts.asc())
            ).all()
            return [
                CandleData(
                    symbol=symbol,
                    ts=r.ts if r.ts.tzinfo else r.ts.replace(tzinfo=timezone.utc),
                    open=float(r.open),
                    high=float(r.high),
                    low=float(r.low),
                    close=float(r.close),
                    volume=float(r.volume),
                    interval="1m",
                    source=str(r.source),
                )
                for r in rows
            ]
    except Exception:
        return []


def build_indicator_bars(
    today_1m: Sequence[CandleData],
    stored_1m: Sequence[CandleData],
    timeframe: str,
    now: datetime,
    symbol: str,
) -> tuple[list[CandleData], list[CandleData]]:
    """
    Returns (today_tf, concat_tf). Session features use today_tf only.
    Prepends last WARMUP_SESSIONS stored trading sessions when today is short.
    """
    tf_min = interval_minutes(timeframe)
    today_tf = resample_1m_to_timeframe(
        ensure_oldest_first(list(today_1m)),
        timeframe=timeframe,
        exclude_in_progress=True,
        now=now,
    )
    today_tf = ensure_oldest_first(today_tf)
    if today_tf:
        check_session_continuity(today_tf, tf_min, symbol)

    concat = list(today_tf)
    if len(today_tf) < MIN_BARS_REQUIRED:
        prior_1m = select_warmup_sessions(stored_1m, now, WARMUP_SESSIONS)
        prior_tf = resample_1m_to_timeframe(
            prior_1m,
            timeframe=timeframe,
            exclude_in_progress=True,
            now=now,
        )
        prior_tf = ensure_oldest_first(prior_tf)
        if prior_tf:
            check_session_continuity(prior_tf, tf_min, symbol)
            if today_tf:
                last_prior, first_today = prior_tf[-1], today_tf[0]
                if session_date_ist(last_prior.ts) >= session_date_ist(first_today.ts):
                    raise DataGapError(symbol, "prior session is not strictly before today")
                if not is_session_open_bar(first_today.ts):
                    raise DataGapError(
                        symbol,
                        "join is not previous session last bar followed by today's first bar",
                    )
            concat = prior_tf + today_tf
            check_session_continuity(concat, tf_min, symbol)

    _dbg(
        "H1",
        "warmup.py:build_indicator_bars",
        "built series",
        {
            "symbol": symbol,
            "today_n": len(today_tf),
            "concat_n": len(concat),
            "needed": MIN_BARS_REQUIRED,
            "tf": timeframe,
        },
    )
    return today_tf, concat
