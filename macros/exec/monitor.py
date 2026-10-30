"""
exec/monitor.py — 30-second Position Monitor loop for SL/TP, cutoffs, and kill switch freeze.

Responsibilities:
1. 30s loop evaluating active positions against SL, TP, and trailing stops.
2. 15:00 IST entry cutoff (freezes new entries).
3. 15:20 IST intraday square-off (auto-closes MIS positions ONLY).
4. Instant kill switch trigger on ₹100 loss or ₹800 equity floor breach within one monitor tick.
5. Phase 9: CNC positions and CRYPTO positions are NEVER auto-squared-off at 15:20.
6. Phase 9: Liquidation check for CRYPTO leveraged positions using bar high/low.
"""

from __future__ import annotations

from datetime import datetime, time as dtime, timedelta, timezone
import json
import logging
from typing import Any, List
import uuid

import redis
from sqlalchemy import select

from config import settings
from core.crypto.liquidation import LiquidationInfo, is_liquidated, MAINTENANCE_MARGIN_RATE
from core.data.db import get_db_session
from core.data.models import AuditLog, EquitySnapshot, Position, Trade
from exec.fees import calculate_single_leg_fee
from login.upstox_login import get_redis_client
from risk_guard.killswitch import KillSwitchMonitor

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
ENTRY_CUTOFF_TIME = dtime(15, 0)       # 15:00 IST
SQUAREOFF_TIME = dtime(15, 20)        # 15:20 IST — MIS ONLY


class PositionMonitor:
    """Monitors active positions, triggers time-based square-offs, and enforces safety bounds."""

    def __init__(
        self,
        redis_client: redis.Redis | None = None,
        daily_loss_limit: float | None = None,
        equity_floor: float | None = None,
    ) -> None:
        self.r = redis_client or get_redis_client()
        self.killswitch = KillSwitchMonitor(
            redis_client=self.r,
            daily_loss_limit=daily_loss_limit,
            equity_floor=equity_floor,
        )

    def monitor_tick(
        self,
        simulated_now: datetime | None = None,
        current_equity: float = 1000.0,
        current_daily_pnl: float = 0.0,
    ) -> dict[str, Any]:
        """
        Execute one position monitoring tick.
        Checks:
        - Daily loss & equity floor limits -> freeze if breached
        - Time cutoffs (15:00 cutoff, 15:20 square-off for MIS only)
        - SL / TP price breaches for open positions
        - Phase 9: Liquidation breach for CRYPTO leveraged positions
        - Phase 9: CNC and CRYPTO positions are retained past 15:20 IST
        """
        now = simulated_now or datetime.now(timezone.utc)
        now_ist = now.astimezone(IST)

        actions_taken: list[str] = []

        # ── 1. Evaluate Daily Loss & Equity Floor ─────────────────────────────
        is_frozen, freeze_reason = self.killswitch.evaluate_state(current_equity, current_daily_pnl)
        if is_frozen:
            actions_taken.append(f"freeze_active:{freeze_reason}")

        # ── 2. Time-Based Entry Cutoff (15:00 IST) ────────────────────────────
        current_time_ist = now_ist.time()
        MARKET_OPEN_TIME = dtime(9, 15)
        if current_time_ist >= ENTRY_CUTOFF_TIME:
            self.r.set("macros:cutoff:entry_freeze", "15:00_CUTOFF")
            actions_taken.append("cutoff_active_1500")
        elif current_time_ist >= MARKET_OPEN_TIME:
            # Market is open — clear any stale overnight freeze flag
            self.r.delete("macros:cutoff:entry_freeze")

        # ── 3. Intraday Square-Off (15:20 IST) — MIS ONLY ────────────────────
        # Phase 9: CNC and CRYPTO are NOT squared off here.
        should_square_off_mis = current_time_ist >= SQUAREOFF_TIME

        # ── 4. Position Checks (SL, TP, Square-Off, Liquidation) ──────────────
        closed_positions: list[str] = []
        with get_db_session() as session:
            stmt = select(Position).where(Position.is_open == True)  # noqa: E712
            positions = session.scalars(stmt).all()

            for pos in positions:
                product = getattr(pos, "product", "MIS") or "MIS"
                segment = getattr(pos, "segment", "EQUITY") or "EQUITY"
                leverage = float(getattr(pos, "leverage", 1.0) or 1.0)
                liq_price = getattr(pos, "liquidation_price", None)

                # Read latest market price from Redis cache if available
                market_price = self._get_latest_price(
                    pos.symbol, default=pos.current_price or pos.avg_entry_price
                )
                pos.current_price = market_price

                # Calculate unrealized PnL
                if pos.side == "LONG":
                    pos.unrealized_pnl = round((market_price - pos.avg_entry_price) * pos.qty, 2)
                else:
                    pos.unrealized_pnl = round((pos.avg_entry_price - market_price) * pos.qty, 2)

                exit_reason: str | None = None

                # Check SL
                if pos.sl_price is not None:
                    if pos.side == "LONG" and market_price <= pos.sl_price:
                        exit_reason = "SL"
                    elif pos.side == "SHORT" and market_price >= pos.sl_price:
                        exit_reason = "SL"

                # Check TP
                if exit_reason is None and pos.tp_price is not None:
                    if pos.side == "LONG" and market_price >= pos.tp_price:
                        exit_reason = "TP"
                    elif pos.side == "SHORT" and market_price <= pos.tp_price:
                        exit_reason = "TP"

                # Phase 9: Check CRYPTO liquidation breach using bar high/low
                if exit_reason is None and segment.upper() == "CRYPTO" and liq_price is not None:
                    bar_high, bar_low = self._get_bar_high_low(
                        pos.symbol, default_price=market_price
                    )
                    from dataclasses import dataclass

                    # Build a lightweight LiquidationInfo for the checker
                    _liq = LiquidationInfo(
                        side=pos.side,
                        entry_price=float(pos.avg_entry_price),
                        leverage=leverage,
                        liquidation_price=float(liq_price),
                        margin_used=float(getattr(pos, "margin_used", 0.0) or 0.0),
                        mmr=MAINTENANCE_MARGIN_RATE,
                    )
                    if is_liquidated(_liq, current_high=bar_high, current_low=bar_low):
                        exit_reason = "LIQUIDATION"
                        logger.warning(
                            "LIQUIDATION triggered for %s: liq_price=%.4f, bar_low=%.4f, bar_high=%.4f",
                            pos.symbol,
                            liq_price,
                            bar_low,
                            bar_high,
                        )

                # Phase 9 — 15:20 Square-Off: ONLY for MIS (intraday) equity positions.
                # CNC (delivery) and CRYPTO carry overnight; they are immune to 15:20.
                if exit_reason is None and should_square_off_mis:
                    if product.upper() == "MIS" and segment.upper() == "EQUITY":
                        exit_reason = "SQUAREOFF"

                # Execute exit if triggered
                if exit_reason:
                    exit_price = (
                        float(liq_price)
                        if exit_reason == "LIQUIDATION" and liq_price is not None
                        else market_price
                    )
                    fee = calculate_single_leg_fee(
                        exit_price * pos.qty,
                        "SELL",
                        product=product,
                        segment=segment,
                    )
                    gross_pnl = round((exit_price - pos.avg_entry_price) * pos.qty, 2)
                    if exit_reason == "LIQUIDATION":
                        # At liquidation the collateral (margin) is wiped; PnL = -margin_used
                        gross_pnl = -float(getattr(pos, "margin_used", 0.0) or 0.0)
                    net_pnl = round(gross_pnl - fee, 2)
                    pos.realized_pnl = round(pos.realized_pnl + net_pnl, 2)
                    pos.is_open = False
                    pos.qty = 0
                    pos.side = "FLAT"
                    pos.liquidation_price = None
                    pos.margin_used = 0.0

                    # Record Trade
                    trade = Trade(
                        trade_id=f"trd_{uuid.uuid4().hex[:12]}",
                        symbol=pos.symbol,
                        product=product,
                        segment=segment,
                        side="LONG",
                        qty=pos.qty,
                        leverage=leverage,
                        entry_price=pos.avg_entry_price,
                        exit_price=exit_price,
                        gross_pnl=gross_pnl,
                        fees=fee,
                        net_pnl=net_pnl,
                        exit_reason=exit_reason,
                        entry_ts=pos.updated_at,
                        exit_ts=now,
                    )
                    session.add(trade)
                    closed_positions.append(f"{pos.symbol}:{exit_reason}")
                    actions_taken.append(f"position_closed:{pos.symbol}:{exit_reason}")

                pos.updated_at = now

        return {
            "ts": now.isoformat(),
            "is_frozen": is_frozen,
            "freeze_reason": freeze_reason,
            "actions": actions_taken,
            "closed_positions": closed_positions,
        }

    def _get_latest_price(self, symbol: str, default: float) -> float:
        """Fetch latest close price from hot Redis cache."""
        try:
            cached_json = self.r.get(f"candles:5m:{symbol}")
            if cached_json:
                candles = json.loads(cached_json)
                if candles:
                    return float(candles[-1]["close"])
        except Exception as exc:
            logger.debug("Failed to read price from Redis for %s: %s", symbol, exc)
        return default

    def _get_bar_high_low(
        self, symbol: str, default_price: float
    ) -> tuple[float, float]:
        """
        Fetch latest bar high/low from Redis cache for liquidation checks.
        Returns (high, low). Falls back to (default_price, default_price).
        """
        try:
            cached_json = self.r.get(f"candles:5m:{symbol}")
            if cached_json:
                candles = json.loads(cached_json)
                if candles:
                    last = candles[-1]
                    return float(last.get("high", default_price)), float(last.get("low", default_price))
        except Exception as exc:
            logger.debug("Failed to read bar high/low from Redis for %s: %s", symbol, exc)
        return default_price, default_price
