"""
core/alerts/discord.py — Discord webhook alerting and owner-only remote command handling.

Implements Phase 6 Discord tasks & security gates:
  - Rich embed webhook alerts for trades, risk limits, and system status.
  - Owner-only command parser tied strictly to DISCORD_OWNER_ID.
  - Security Gate: Non-owner commands are ignored and logged as security warnings.
  - Security Gate: 'resume' via Discord is strictly refused (must be resumed locally
    from Dashboard controls with step-up verification).
  - 'panic' engages Redis kill switch and emergency square-off.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import httpx
from redis import Redis

from config import settings

logger = logging.getLogger(__name__)

COLOR_GREEN = 0x2ECC71
COLOR_AMBER = 0xF39C12
COLOR_RED = 0xE74C3C
COLOR_BLUE = 0x3498DB


class DiscordAlerter:
    """
    Sends rich notification embeds to Discord via incoming webhook.
    """

    def __init__(self, webhook_url: str | None = None) -> None:
        url = webhook_url or settings.DISCORD_WEBHOOK_URL.get_secret_value()
        self.webhook_url = url.strip() if url else ""

    def is_configured(self) -> bool:
        return bool(
            self.webhook_url and self.webhook_url.startswith("https://discord.com/api/webhooks/")
        )

    def send_alert(
        self,
        title: str,
        description: str | None = None,
        color: int = COLOR_BLUE,
        fields: list[dict[str, Any]] | None = None,
        *,
        message: str | None = None,
    ) -> bool:
        """
        Send a formatted Discord embed alert.
        Accepts either 'description' or 'message' for the embed body.
        Returns True if sent successfully, False otherwise (never raises).
        """
        body = description if description is not None else (message or "")
        if not self.is_configured():
            logger.debug("Discord webhook not configured; skipping alert '%s'", title)
            return False

        payload = {
            "embeds": [
                {
                    "title": title,
                    "description": body,
                    "color": color,
                    "fields": fields or [],
                    "timestamp": datetime.now(UTC).isoformat(),
                    "footer": {"text": f"Macros [{settings.MACROS_ENV}]"},
                }
            ]
        }

        try:
            with httpx.Client(timeout=5.0) as client:
                resp = client.post(self.webhook_url, json=payload)
                resp.raise_for_status()
                return True
        except Exception as exc:
            logger.warning("Failed to send Discord alert '%s': %s", title, exc)
            return False


class DiscordCommandHandler:
    """
    Handles owner-only Discord slash/chat commands.
    Enforces that only DISCORD_OWNER_ID can invoke commands, and remote 'resume' is blocked.
    """

    def __init__(
        self,
        redis_client: Redis[bytes] | None = None,
        alerter: DiscordAlerter | None = None,
        owner_id: str | None = None,
    ) -> None:
        self.redis = redis_client
        self.alerter = alerter or DiscordAlerter()
        self.owner_id = str(owner_id if owner_id is not None else settings.DISCORD_OWNER_ID).strip()

    def handle_command(self, sender_id: str, command_line: str) -> tuple[bool, str]:
        """
        Process an incoming command.
        Returns:
            (success: bool, response_message: str)
        """
        clean_sender = str(sender_id).strip()

        # Security Gate 3: Owner ID Verification
        if not self.owner_id or clean_sender != self.owner_id:
            logger.warning(
                "Security Gate 3: Unauthorized Discord command attempted by sender_id='%s'",
                clean_sender,
            )
            return False, "Unauthorized: Only the designated system owner can execute commands."

        parts = command_line.strip().split()
        if not parts:
            return False, "Empty command."

        cmd = parts[0].lower().lstrip("/")

        # Security Gate 3: Remote Resume Prohibition
        if cmd == "resume":
            logger.warning("Owner attempted 'resume' via Discord; refusing per safety policy.")
            return False, (
                "Resume is strictly disabled via Discord for safety. "
                "You must review system health and resume locally via the Dashboard Controls."
            )

        if cmd == "status":
            return self._cmd_status()
        elif cmd == "pause":
            return self._cmd_pause()
        elif cmd == "panic":
            return self._cmd_panic()
        elif cmd == "report":
            return self._cmd_report()
        else:
            return False, (
                f"Unknown command '{cmd}'. Available commands: status, pause, panic, report."
            )

    def _cmd_pause(self) -> tuple[bool, str]:
        """Pause new order entries."""
        if self.redis:
            self.redis.set("macros:paused", "1")
        logger.info("Discord command: TRADING PAUSED by owner")
        self.alerter.send_alert(
            title="Trading Paused",
            description="New trade entries have been paused via Discord command.",
            color=COLOR_AMBER,
        )
        return True, "Trading has been PAUSED. No new orders will be submitted."

    def _cmd_panic(self) -> tuple[bool, str]:
        """Engage emergency kill switch and request immediate position square-off."""
        if self.redis:
            self.redis.set("macros:kill_switch", "1")
            self.redis.set("macros:paused", "1")
            self.redis.publish("macros:events", "PANIC_TRIGGERED")
        logger.critical("Discord command: PANIC TRIGGERED by owner")
        self.alerter.send_alert(
            title="PANIC ENGAGED",
            description="Emergency kill switch activated via Discord. Squaring off all positions.",
            color=COLOR_RED,
        )
        return True, "PANIC ACTIVATED: Emergency kill switch engaged. Square-off initiated."

    def _cmd_status(self) -> tuple[bool, str]:
        """Return system status overview."""
        is_paused = False
        kill_switch = False
        if self.redis:
            is_paused = bool(self.redis.get("macros:paused") == b"1")
            kill_switch = bool(self.redis.get("macros:kill_switch") == b"1")

        state = "PANIC / HALTED" if kill_switch else ("PAUSED" if is_paused else "ACTIVE")
        msg = (
            f"**Macros System Status**\n"
            f"• State: `{state}`\n"
            f"• Environment: `{settings.MACROS_ENV}`\n"
            f"• Daily Loss Limit: ₹{settings.DAILY_LOSS_LIMIT_INR:.2f}\n"
            f"• Equity Floor: ₹{settings.EQUITY_FLOOR_INR:.2f}\n"
            f"• Max Leverage: {settings.MAX_LEVERAGE}x\n"
            f"• Cutoff Time: {settings.ENTRY_CUTOFF_IST} IST\n"
        )
        return True, msg

    def _cmd_report(self) -> tuple[bool, str]:
        """Return end-of-day / current session report."""
        msg = (
            f"**Macros Daily Report**\n"
            f"• Environment: `{settings.MACROS_ENV}`\n"
            f"• Capital: ₹{settings.START_CAPITAL_INR:.2f}\n"
            f"• Daily Loss Limit: ₹{settings.DAILY_LOSS_LIMIT_INR:.2f}\n"
            f"• Status: Operational\n"
        )
        return True, msg
