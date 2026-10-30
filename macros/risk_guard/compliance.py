"""
risk_guard/compliance.py — Exchange and compliance rule validation.

Enforces:
1. Rate limit (<= 2 orders / second)
2. Price tick size alignment
3. No short-selling on delivery (CNC) products — Phase 9 Security Gate
4. Leverage cap for CRYPTO segment orders — Phase 9 Security Gate
"""

from __future__ import annotations

import collections
import logging
import time
from typing import Deque

from config import settings

logger = logging.getLogger(__name__)


class ComplianceError(ValueError):
    """Raised when an order violates regulatory or broker compliance."""
    pass


# Alias for Phase 9 test suite compatibility
ComplianceViolation = ComplianceError


class ComplianceValidator:
    """Validates structural compliance before signing."""

    def __init__(self, max_orders_per_sec: int | None = None) -> None:
        self.max_orders_per_sec = max_orders_per_sec or settings.MAX_ORDERS_PER_SEC
        self._timestamps: Deque[float] = collections.deque()

    def check_rate_limit(self) -> None:
        """Enforce maximum orders per second to comply with exchange API thresholds."""
        now = time.time()
        # Drop timestamps older than 1.0 second
        while self._timestamps and now - self._timestamps[0] >= 1.0:
            self._timestamps.popleft()

        if len(self._timestamps) >= self.max_orders_per_sec:
            raise ComplianceError(
                f"Order rate limit ({self.max_orders_per_sec}/s) exceeded. Throttling."
            )
        self._timestamps.append(now)

    def validate_tick_size(self, price: float, tick_size: float = 0.05) -> None:
        """Validate price adheres to tick size granularity."""
        remainder = round(price % tick_size, 4)
        if remainder not in (0.0, round(tick_size, 4)):
            raise ComplianceError(
                f"Price {price} is not aligned with tick size {tick_size} (remainder: {remainder})"
            )

    def validate_product_side(self, side: str, product: str) -> None:
        """Disallow short selling on delivery (CNC) orders — Phase 9 Security Gate."""
        if product.upper() == "CNC" and side.upper() == "SELL":
            raise ComplianceError(
                "Short selling is forbidden for delivery (CNC) segment. "
                "Phase 9 Security Gate: naked short sell in CNC rejected."
            )

    def validate_leverage(  # noqa: E501
        self, leverage: float, segment: str = "EQUITY", product: str = "MIS"
    ) -> None:
        """
        Enforce leverage cap:
        - CNC (delivery equity) orders cannot use leverage > 1.0.
        - MIS intraday equity has no cap (risk guard caps handle position sizing).
        - CRYPTO orders can use up to settings.MAX_LEVERAGE (5.0x).
        :raises ComplianceError: If leverage < 1.0 or (CRYPTO and leverage > MAX_LEVERAGE).
        """
        if segment.upper() == "EQUITY" and product.upper() == "CNC" and leverage > 1.0:
            raise ComplianceError(
                f"Leverage {leverage}x is not permitted for delivery (CNC) orders."
            )
        if leverage < 1.0:
            raise ComplianceError(
                f"Leverage {leverage}x is below minimum 1.0x."
            )
        # Leverage cap (MAX_LEVERAGE) applies to CRYPTO only; MIS equity sizing is
        # managed by the position-sizing module and risk caps, not a flat leverage gate.
        if segment.upper() == "CRYPTO" and leverage > settings.MAX_LEVERAGE:
            raise ComplianceError(
                f"Leverage {leverage}x exceeds MAX_LEVERAGE ({settings.MAX_LEVERAGE}x). "
                "Phase 9 Security Gate: crypto leverage cap enforced."
            )

    def validate_crypto_order(self, side: str, product: str, segment: str, leverage: float) -> None:
        """
        Convenience validator for a full Phase 9 crypto/CNC order check.

        Calls both validate_product_side and validate_leverage.
        """
        self.validate_product_side(side, product)
        self.validate_leverage(leverage, segment)
