"""
risk_guard/killswitch.py — Kill switch for daily loss limit and equity floor.

Rules:
- Daily loss limit: ₹100 freeze (stated)
- Equity floor: ₹800 freeze (stated)
- When frozen: All new entries are blocked. Exit orders are allowed to run.
"""

from __future__ import annotations

import logging
from typing import Tuple

import redis
from sqlalchemy import select

from config import settings
from core.data.db import get_db_session
from core.data.models import AuditLog, EquitySnapshot
from login.upstox_login import get_redis_client

logger = logging.getLogger(__name__)

KILLSWITCH_REDIS_KEY = "macros:freeze:kill_switch"


class KillSwitchMonitor:
    """Monitors capital thresholds and activates trading freezes."""

    def __init__(
        self,
        redis_client: redis.Redis | None = None,
        daily_loss_limit: float | None = None,
        equity_floor: float | None = None,
    ) -> None:
        self.r = redis_client or get_redis_client()
        self.daily_loss_limit = daily_loss_limit or settings.DAILY_LOSS_LIMIT_INR
        self.equity_floor = equity_floor or settings.EQUITY_FLOOR_INR

    def is_frozen(self) -> Tuple[bool, str | None]:
        """Check if trading entries are currently frozen in Redis."""
        freeze_val = (
            self.r.get(KILLSWITCH_REDIS_KEY)
            or self.r.get("macros:kill_switch")
            or self.r.get("macros:freeze:global")
        )
        if freeze_val:
            return True, str(freeze_val)
        return False, None

    def trigger_freeze(self, reason: str, equity: float, daily_pnl: float) -> None:
        """Set freeze state in Redis, write EquitySnapshot and audit_log."""
        logger.error("KILL SWITCH ACTIVATED: %s (Equity=₹%.2f, Daily PnL=₹%.2f)", reason, equity, daily_pnl)
        self.r.set(KILLSWITCH_REDIS_KEY, reason)

        try:
            with get_db_session() as session:
                snapshot = EquitySnapshot(
                    equity=equity,
                    cash=equity,
                    daily_pnl=daily_pnl,
                    is_frozen=True,
                    freeze_reason=reason,
                )
                session.add(snapshot)
                session.add(
                    AuditLog(
                        actor="kill_switch",
                        action="kill_switch_activated",
                        payload={"reason": reason, "equity": equity, "daily_pnl": daily_pnl},
                        status="REJECTED",
                    )
                )
        except Exception as exc:
            logger.debug("Could not record freeze in DB (offline/test mode): %s", exc)

    def clear_freeze(self) -> None:
        """Clear freeze flag in Redis (only authorized via owner action)."""
        self.r.delete(KILLSWITCH_REDIS_KEY)
        logger.info("Kill switch freeze cleared.")

    def evaluate_state(self, current_equity: float, current_daily_pnl: float) -> Tuple[bool, str | None]:
        """
        Evaluate current account equity and daily PnL against hard thresholds.
        Returns:
          (is_frozen, reason)
        """
        # 1. Daily loss threshold: loss >= DAILY_LOSS_LIMIT_INR (i.e. daily_pnl <= -100)
        if current_daily_pnl <= -abs(self.daily_loss_limit):
            reason = f"Daily loss limit breached: PnL=₹{current_daily_pnl:.2f} (Limit: -₹{self.daily_loss_limit:.2f})"
            self.trigger_freeze(reason, current_equity, current_daily_pnl)
            return True, reason

        # 2. Equity floor threshold: equity <= EQUITY_FLOOR_INR (i.e. equity <= 800)
        if current_equity <= self.equity_floor:
            reason = f"Equity floor breached: Equity=₹{current_equity:.2f} (Floor: ₹{self.equity_floor:.2f})"
            self.trigger_freeze(reason, current_equity, current_daily_pnl)
            return True, reason

        # Check existing flag
        return self.is_frozen()
