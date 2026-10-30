"""
risk_guard/client.py — HTTP client for macros-core to query the isolated risk-guard service.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from config import settings

logger = logging.getLogger(__name__)


class RemoteRiskGuardClient:
    """Client used by macros-core to request order approval and signing from risk-guard."""

    def __init__(self, base_url: str | None = None, timeout: float = 10.0) -> None:
        url = base_url or getattr(settings, "RISK_GUARD_URL", "http://risk-guard:8000") or "http://risk-guard:8000"
        self.base_url = str(url).rstrip("/")
        self.timeout = timeout
        self._http = httpx.Client(timeout=self.timeout)

    def evaluate_proposal(
        self,
        proposal: dict[str, Any],
        current_equity: float,
        current_daily_pnl: float,
        current_open_positions: int,
        available_cash: float,
        open_positions_notional: float = 0.0,
        open_positions_used_margin: float = 0.0,
    ) -> tuple[str, int, str | None, dict[str, Any] | None]:
        """
        Send proposal to risk-guard service.
        Returns: (verdict, approved_qty, reason, signed_order)
        """
        url = f"{self.base_url}/evaluate_proposal"
        payload = {
            "proposal": proposal,
            "current_equity": float(current_equity),
            "current_daily_pnl": float(current_daily_pnl),
            "current_open_positions": int(current_open_positions),
            "available_cash": float(available_cash),
            "open_positions_notional": float(open_positions_notional),
            "open_positions_used_margin": float(open_positions_used_margin),
        }
        try:
            resp = self._http.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
            return (
                data.get("verdict", "REJECTED"),
                int(data.get("approved_qty", 0)),
                data.get("reason"),
                data.get("signed_order"),
            )
        except Exception as exc:
            logger.error("Failed to query risk-guard service at %s: %s", url, exc)
            return "REJECTED", 0, f"Risk Guard service error: {exc}", None

    def verify_order(self, order: dict[str, Any]) -> bool:
        """Verify order HMAC signature via isolated risk-guard service."""
        url = f"{self.base_url}/verify_order"
        try:
            resp = self._http.post(url, json=order)
            resp.raise_for_status()
            data = resp.json()
            return bool(data.get("valid", False))
        except Exception as exc:
            logger.error("Failed to verify order with risk-guard at %s: %s", url, exc)
            return False

    def close(self) -> None:
        self._http.close()

