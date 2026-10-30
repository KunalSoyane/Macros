"""
core/research/calendar.py — Macro, economic, and earnings events calendar.

Defines no-trade windows around high-impact events:
  - Macro announcements: RBI MPC rate decisions, Union Budget, CPI inflation, GDP, US FOMC.
  - Stock-specific events: Quarterly earnings announcements, board meetings.

When current time falls inside [event_time - blackout_before, event_time + blackout_after],
trading proposals are flagged as in_no_trade_window.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


@dataclass
class MacroEvent:
    """An economic or earnings event that triggers a no-trade window."""

    title: str
    event_time: datetime
    impact: str = "HIGH"  # "HIGH" | "MEDIUM" | "LOW"
    symbol: str = "ALL"  # "ALL" for market-wide macro; or specific ticker e.g. "INFY"
    blackout_before_min: int = 30
    blackout_after_min: int = 30
    description: str = ""

    def is_in_blackout(self, check_time: datetime, target_symbol: str) -> bool:
        """
        Check if check_time falls within this event's blackout window for target_symbol.
        """
        # Symbol match: event must be ALL or match target_symbol
        if self.symbol != "ALL" and self.symbol.upper() != target_symbol.upper():
            return False

        # Only HIGH and MEDIUM impact trigger blackout windows
        if self.impact.upper() not in ("HIGH", "MEDIUM"):
            return False

        # Ensure timezone awareness
        t = check_time if check_time.tzinfo else check_time.replace(tzinfo=UTC)
        ev_t = self.event_time if self.event_time.tzinfo else self.event_time.replace(tzinfo=UTC)

        start = ev_t - timedelta(minutes=self.blackout_before_min)
        end = ev_t + timedelta(minutes=self.blackout_after_min)
        return start <= t <= end


class MacroCalendar:
    """
    Manages known high-impact macro and corporate events to guard against volatile event risk.
    """

    def __init__(self, events: Sequence[MacroEvent] | None = None) -> None:
        self._events: list[MacroEvent] = list(events) if events else []

    def add_event(self, event: MacroEvent) -> None:
        """Add an event to the calendar."""
        self._events.append(event)

    def clear(self) -> None:
        """Clear all events."""
        self._events.clear()

    def get_active_blackout(
        self,
        symbol: str,
        check_time: datetime | None = None,
    ) -> tuple[bool, str | None]:
        """
        Determine if symbol is currently in an active no-trade blackout window.
        Returns:
            (True, reason_description) if in blackout.
            (False, None) if clear to trade.
        """
        t = check_time or datetime.now(UTC)
        for ev in self._events:
            if ev.is_in_blackout(t, symbol):
                reason = (
                    f"Macro blackout: '{ev.title}' ({ev.impact} impact) at "
                    f"{ev.event_time.isoformat()} "
                    f"(±{ev.blackout_before_min}m/{ev.blackout_after_min}m)"
                )
                return True, reason

        return False, None

    def get_upcoming_events(
        self,
        symbol: str = "ALL",
        start_time: datetime | None = None,
        within_hours: int = 24,
    ) -> list[MacroEvent]:
        """List events occurring within the next N hours."""
        t_start = start_time or datetime.now(UTC)
        if not t_start.tzinfo:
            t_start = t_start.replace(tzinfo=UTC)
        t_end = t_start + timedelta(hours=within_hours)

        res: list[MacroEvent] = []
        for ev in self._events:
            ev_t = ev.event_time if ev.event_time.tzinfo else ev.event_time.replace(tzinfo=UTC)
            if t_start <= ev_t <= t_end:
                if symbol == "ALL" or ev.symbol in ("ALL", symbol):
                    res.append(ev)
        return res
