"""
core/analysis/sanity.py — Price Sanity Guard.

Validates that proposed order entry prices do not deviate unreasonably
from the last verified real close (default threshold: 3.0%).
Breaches trigger an immediate symbol trading halt and audit alert.
"""

from __future__ import annotations

import logging
from typing import Any

import redis

from config import settings
from core.alerts.discord import DiscordAlerter
from core.data.db import get_db_session
from core.data.models import AuditLog
from login.upstox_login import get_redis_client

logger = logging.getLogger(__name__)


class PriceSanityBreachError(ValueError):
    """Raised when proposed entry price deviates beyond allowable limit from last close."""
    pass


class PriceSanityGuard:
    """Verifies proposed prices against last known real market close."""

    def __init__(
        self,
        max_deviation_pct: float | None = None,
        redis_client: redis.Redis | None = None,
    ) -> None:
        self.max_deviation_pct = (
            max_deviation_pct
            if max_deviation_pct is not None
            else getattr(settings, "SANITY_MAX_DEVIATION_PCT", 3.0)
        )
        self.r = redis_client or get_redis_client()
        self.alerter = DiscordAlerter()

    def check_sanity(
        self,
        symbol: str,
        proposed_price: float,
        last_close: float,
    ) -> bool:
        """
        Check if proposed_price is within max_deviation_pct of last_close.
        Returns True if sane.
        Raises PriceSanityBreachError if deviation exceeds threshold.
        """
        if last_close <= 0.0 or proposed_price <= 0.0:
            raise PriceSanityBreachError(
                f"Invalid non-positive price for sanity check: proposed={proposed_price}, last_close={last_close}"
            )

        deviation_pct = abs(proposed_price - last_close) / last_close * 100.0

        if deviation_pct > self.max_deviation_pct:
            error_msg = (
                f"🚨 Price Sanity Breach: {symbol} proposed ₹{proposed_price:.2f} "
                f"deviates {deviation_pct:.2f}% from last close ₹{last_close:.2f} "
                f"(max allowed: {self.max_deviation_pct:.1f}%)"
            )
            logger.error(error_msg)

            # 1. Set symbol freeze in Redis (30 minute TTL)
            try:
                self.r.set(
                    f"macros:freeze:sanity_halt:{symbol}",
                    f"Price sanity breach ({deviation_pct:.2f}% deviation)",
                    ex=1800,
                )
            except Exception as r_exc:
                logger.debug("Could not record sanity halt in Redis: %s", r_exc)

            # 2. Record audit log
            try:
                with get_db_session() as session:
                    session.add(
                        AuditLog(
                            event_type="PRICE_SANITY_BREACH",
                            entity_id=symbol,
                            details={
                                "symbol": symbol,
                                "proposed_price": proposed_price,
                                "last_close": last_close,
                                "deviation_pct": round(deviation_pct, 4),
                                "max_deviation_pct": self.max_deviation_pct,
                            },
                            status="REJECTED",
                        )
                    )
            except Exception as db_exc:
                logger.debug("Could not record sanity breach audit log: %s", db_exc)

            # 3. Dispatch Discord alert
            try:
                self.alerter.send_alert(
                    title="🚨 Price Sanity Halt Triggered",
                    description=(
                        f"Trading halted on **{symbol}**.\n"
                        f"Proposed Price: **₹{proposed_price:,.2f}**\n"
                        f"Last Verified Close: **₹{last_close:,.2f}**\n"
                        f"Deviation: **{deviation_pct:.2f}%** (Limit: {self.max_deviation_pct:.1f}%)"
                    ),
                    color=0xE74C3C,
                )
            except Exception as a_exc:
                logger.debug("Could not send Discord sanity alert: %s", a_exc)

            raise PriceSanityBreachError(error_msg)

        return True

