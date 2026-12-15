"""
risk_guard/killswitch.py — Kill switch for daily loss limit and equity floor.

Rules:
- Daily loss limit: settings.DAILY_LOSS_LIMIT_INR (default ₹1,000 / 10% of start capital)
- Equity floor: settings.EQUITY_FLOOR_INR (default ₹8,000 / 80% of start capital)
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

KILL_SWITCH_KEYS = (
    "macros:freeze:kill_switch",
    "freeze:kill_switch",
    "macros:kill_switch",
    "kill_switch",
    "macros:kill_switch:active",
    "kill_switch:active",
    "macros:freeze:global",
    "freeze:global",
    "macros:paused",
    "paused",
)


class KillSwitchMonitor:
    """Monitors capital thresholds and activates trading freezes."""

    def __init__(
        self,
        redis_client: redis.Redis | None = None,
        daily_loss_limit: float | None = None,
        equity_floor: float | None = None,
    ) -> None:
        self.r = redis_client or get_redis_client()
        self.daily_loss_limit = (
            daily_loss_limit if daily_loss_limit is not None else float(settings.DAILY_LOSS_LIMIT_INR)
        )
        self.equity_floor = (
            equity_floor if equity_floor is not None else float(settings.EQUITY_FLOOR_INR)
        )

    def is_frozen(self) -> Tuple[bool, str | None]:
        """Check if trading entries are currently frozen in Redis."""
        for key in KILL_SWITCH_KEYS:
            val = self.r.get(key)
            if val:
                val_str = val.decode("utf-8", errors="replace") if isinstance(val, bytes) else str(val)
                return True, f"{key}={val_str}"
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
        # 1. Daily loss threshold: loss >= DAILY_LOSS_LIMIT_INR (i.e. daily_pnl <= -daily_loss_limit)
        if current_daily_pnl <= -abs(self.daily_loss_limit):
            reason = f"Daily loss limit breached: PnL=₹{current_daily_pnl:.2f} (Limit: -₹{self.daily_loss_limit:.2f})"
            self.trigger_freeze(reason, current_equity, current_daily_pnl)
            return True, reason

        # 2. Equity floor threshold: equity <= EQUITY_FLOOR_INR (i.e. equity <= equity_floor)
        if current_equity <= self.equity_floor:
            reason = f"Equity floor breached: Equity=₹{current_equity:.2f} (Floor: ₹{self.equity_floor:.2f})"
            self.trigger_freeze(reason, current_equity, current_daily_pnl)
            return True, reason

        # Check existing flag
        return self.is_frozen()
