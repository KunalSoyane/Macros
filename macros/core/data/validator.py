"""
core/data/validator.py — Candle validation, anomaly filtering, and staleness detection.

Enforces:
1. Valid positive prices (O, H, L, C > 0)
2. No NaN, null, or Inf values
3. Geometric invariants: High >= Low, High >= Open, High >= Close, Low <= Open, Low <= Close
4. Spike / Outlier rejection
5. Staleness detection during trading hours (09:15–15:30 IST for NSE/BSE)
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta, timezone
import logging
import math
from typing import Any

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
NSE_MARKET_OPEN = dtime(9, 15)
NSE_MARKET_CLOSE = dtime(15, 30)


class CandleValidationError(ValueError):
    """Raised when candle data fails structural or financial sanity checks."""
    pass


@dataclass(frozen=True)
class CandleData:
    symbol: str
    ts: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    interval: str = "5m"
    source: str = "upstox"


class CandleValidator:
    """Validates individual candles and time series streams."""

    def __init__(
        self,
        max_single_candle_pct_change: float = 0.20,
        max_daily_candle_pct_change: float | None = None,
    ) -> None:
        """
        :param max_single_candle_pct_change: Maximum allowed absolute price move within one intraday candle
               (default 20% limit).
        :param max_daily_candle_pct_change: Configurable limit for daily bars when volume > 0
               (defaults to settings.MAX_DAILY_CANDLE_PCT_CHANGE, 0.25).
        """
        self.max_single_candle_pct_change = max_single_candle_pct_change
        if max_daily_candle_pct_change is not None:
            self.max_daily_candle_pct_change = max_daily_candle_pct_change
        else:
            from config import settings
            self.max_daily_candle_pct_change = float(
                getattr(settings, "MAX_DAILY_CANDLE_PCT_CHANGE", 0.25)
            )

    def validate_single(self, candle: CandleData) -> None:
        """
        Validate a single candle's values and invariants.
        Raises CandleValidationError if invalid.
        """
        # 1. Null / NaN / Inf checks
        for name, val in [
            ("open", candle.open),
            ("high", candle.high),
            ("low", candle.low),
            ("close", candle.close),
            ("volume", candle.volume),
        ]:
            if val is None or math.isnan(val) or math.isinf(val):
                raise CandleValidationError(f"Invalid non-finite or null value for {name}: {val}")

        # 2. Strict positive bounds
        if candle.open <= 0 or candle.high <= 0 or candle.low <= 0 or candle.close <= 0:
            raise CandleValidationError(
                f"Negative or zero price detected: O={candle.open}, H={candle.high}, L={candle.low}, C={candle.close}"
            )

        if candle.volume < 0:
            raise CandleValidationError(f"Negative volume detected: V={candle.volume}")

        # 3. Geometric consistency invariants
        if candle.high < candle.low:
            raise CandleValidationError(f"High ({candle.high}) is lower than Low ({candle.low})")

        if candle.high < candle.open:
            raise CandleValidationError(f"High ({candle.high}) is lower than Open ({candle.open})")

        if candle.high < candle.close:
            raise CandleValidationError(f"High ({candle.high}) is lower than Close ({candle.close})")

        if candle.low > candle.open:
            raise CandleValidationError(f"Low ({candle.low}) is higher than Open ({candle.open})")

        if candle.low > candle.close:
            raise CandleValidationError(f"Low ({candle.low}) is higher than Close ({candle.close})")

        # 4. Intra-candle extreme outlier spike filter
        intrabar_range = (candle.high - candle.low) / candle.open
        is_daily = candle.interval.lower() in ("day", "1d", "daily")
        if is_daily:
            limit = self.max_daily_candle_pct_change
            if intrabar_range > limit or (
                intrabar_range > self.max_single_candle_pct_change and candle.volume <= 0
            ):
                raise CandleValidationError(
                    f"Daily candle range ({intrabar_range:.2%}) exceeds spike limit ({limit:.2%}) or has zero volume"
                )
        elif intrabar_range > self.max_single_candle_pct_change:
            raise CandleValidationError(
                f"Candle range ({intrabar_range:.2%}) exceeds spike limit ({self.max_single_candle_pct_change:.2%})"
            )

    def validate_series(self, candles: list[CandleData]) -> list[CandleData]:
        """
        Validate an ordered sequence of candles.
        Discards invalid candles and returns only clean, strictly valid candles.
        """
        valid_candles: list[CandleData] = []
        for c in candles:
            try:
                self.validate_single(c)
                valid_candles.append(c)
            except CandleValidationError as err:
                logger.warning("Rejected malformed candle for %s at %s: %s", c.symbol, c.ts, err)
        return valid_candles

    def check_staleness(
        self,
        latest_ts: datetime,
        now_utc: datetime | None = None,
        max_missing_candles: int = 2,
        candle_interval_min: int = 5,
        is_crypto: bool = False,
    ) -> tuple[bool, str]:
        """
        Check if the latest candle is stale.
        For Indian equity: checks only during active trading hours (09:15 to 15:30 IST weekdays).
        For crypto: checks continuously 24/7.
        Returns: (is_stale, reason_message)
        """
        now = now_utc or datetime.now(timezone.utc)
        latest_utc = latest_ts if latest_ts.tzinfo is not None else latest_ts.replace(tzinfo=timezone.utc)
        elapsed = now - latest_utc

        if is_crypto:
            # 24/7 market
            threshold = timedelta(minutes=max_missing_candles * candle_interval_min + 2)
            if elapsed > threshold:
                return True, f"Crypto feed stale: last candle at {latest_utc.isoformat()}, elapsed {elapsed}"
            return False, "Active"

        # Indian equity market checks (IST)
        now_ist = now.astimezone(IST)
        # Check weekday (Monday=0 ... Friday=4)
        if now_ist.weekday() >= 5:
            return False, "Market closed (Weekend)"

        current_time = now_ist.time()
        if current_time < NSE_MARKET_OPEN:
            return False, "Market pre-open"
        if current_time > NSE_MARKET_CLOSE:
            return False, "Market closed for the day"

        threshold = timedelta(minutes=max_missing_candles * candle_interval_min + 3)
        if elapsed > threshold:
            return True, f"NSE/BSE equity feed stale during trading hours: {elapsed.total_seconds() / 60:.1f}m since last candle"

        return False, "Active"
