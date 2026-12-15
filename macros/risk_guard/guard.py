"""
risk_guard/guard.py — Central Risk Guard orchestrator.

Integrates:
- Kill switch check (blocks entries, permits exits)
- Compliance rules (rate limit, tick sizes, product constraints)
- Risk caps & Shrink-before-block position sizing
- HMAC-SHA256 order signing
- Decision persistence
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, time as dt_time
from typing import Any
import zoneinfo

import redis

from core.data.db import get_db_session
from core.data.models import Decision
from login.upstox_login import get_redis_client
from risk_guard.caps import CapBreachError, RiskCapsValidator
from risk_guard.compliance import ComplianceError, ComplianceValidator
from risk_guard.killswitch import KillSwitchMonitor
from risk_guard.shrink import shrink_proposal_size
from risk_guard.signer import build_signed_order

try:
    from config import settings
except ImportError:
    try:
        from macros.config import settings  # type: ignore[no-reuse-def]
    except ImportError:
        settings = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


class RiskGuard:
    """Evaluates strategy proposals, applies shrink-before-block, and signs valid orders."""

    def __init__(self, redis_client: redis.Redis | None = None) -> None:
        self.r = redis_client or get_redis_client()
        self.caps = RiskCapsValidator()
        self.shrink = shrink_proposal_size
        self.compliance = ComplianceValidator()
        self.killswitch = KillSwitchMonitor(redis_client=self.r)
        self._db_available: bool | None = None

    def process_proposal(
        self,
        proposal: dict[str, Any],
        current_equity: float,
        current_daily_pnl: float,
        current_open_positions: int,
        available_cash: float,
        open_positions_notional: float = 0.0,
        open_positions_used_margin: float = 0.0,
        current_time: Any | None = None,
    ) -> tuple[Decision, dict[str, Any] | None]:
        """
        Evaluate a trade proposal.
        Returns:
          (Decision, signed_order_dict | None)
        """
        proposal_id = str(proposal.get("proposal_id", uuid.uuid4().hex[:16]))
        symbol = str(proposal.get("symbol", ""))
        strategy = str(proposal.get("strategy", "unknown"))
        side = str(proposal.get("side", "BUY")).upper()
        requested_qty = int(proposal.get("qty", 0))
        price = float(proposal.get("price", 0.0))
        sl = float(proposal.get("sl", 0.0))
        product = str(proposal.get("product", "MIS")).upper()
        segment = str(proposal.get("segment", "EQUITY")).upper()
        leverage = float(proposal.get("leverage", 1.0))
        order_type = str(proposal.get("order_type", "MARKET")).upper()
        is_exit = bool(proposal.get("is_exit", False))

        # ── 1. Kill Switch Check ───────────────────────────────────────────────
        frozen, freeze_reason = self.killswitch.evaluate_state(current_equity, current_daily_pnl)
        if frozen and not is_exit:
            reason = f"Entry rejected: Trading frozen ({freeze_reason})"
            decision = self._record_decision(
                proposal_id=proposal_id,
                symbol=symbol,
                strategy=strategy,
                verdict="REJECTED",
                requested_qty=requested_qty,
                approved_qty=0,
                reason=reason,
            )
            return decision, None

        # ── 1b. Data Provenance Check (Phase A1) ──────────────────────────────
        prop_source = str(proposal.get("source", "upstox_live"))
        _env = getattr(settings, "MACROS_ENV", "dev") if settings is not None else "dev"
        if _env != "dev" and prop_source == "synthetic":
            reason = f"Entry rejected: Synthetic data source forbidden in {_env} mode"
            decision = self._record_decision(
                proposal_id=proposal_id,
                symbol=symbol,
                strategy=strategy,
                verdict="REJECTED",
                requested_qty=requested_qty,
                approved_qty=0,
                reason=reason,
            )
            return decision, None

        # ── 1c. Time Cutoff Check (Step 0.h) ──────────────────────────────────
        if not is_exit and segment != "CRYPTO":
            if current_time is not None:
                if isinstance(current_time, datetime):
                    now_ist = current_time.astimezone(zoneinfo.ZoneInfo("Asia/Kolkata")) if current_time.tzinfo else current_time
                    check_time = now_ist.time()
                else:
                    check_time = current_time
            elif proposal.get("ts"):
                try:
                    p_dt = datetime.fromisoformat(str(proposal["ts"]))
                    check_time = p_dt.astimezone(zoneinfo.ZoneInfo("Asia/Kolkata")).time() if p_dt.tzinfo else p_dt.time()
                except Exception:
                    check_time = datetime.now(zoneinfo.ZoneInfo("Asia/Kolkata")).time()
            else:
                check_time = datetime.now(zoneinfo.ZoneInfo("Asia/Kolkata")).time()

            cutoff_str = getattr(settings, "ENTRY_CUTOFF_IST", "15:00") if settings is not None else "15:00"
            try:
                ch, cm = [int(x) for x in cutoff_str.split(":")]
                cutoff_time = dt_time(ch, cm)
            except Exception:
                cutoff_time = dt_time(15, 0)
            if check_time >= cutoff_time:
                reason = f"Entry rejected: Past intraday entry cutoff {cutoff_str} IST (current time {check_time.strftime('%H:%M')} IST)"
                decision = self._record_decision(
                    proposal_id=proposal_id,
                    symbol=symbol,
                    strategy=strategy,
                    verdict="REJECTED",
                    requested_qty=requested_qty,
                    approved_qty=0,
                    reason=reason,
                )
                return decision, None

        # ── 2. Compliance Checks ───────────────────────────────────────────────
        try:
            self.compliance.check_rate_limit()
            if price > 0:
                self.compliance.validate_tick_size(price)
            self.compliance.validate_product_side(side, product)  # Phase 9: CNC short gate
            self.compliance.validate_leverage(leverage, segment=segment, product=product)
        except ComplianceError as exc:
            decision = self._record_decision(
                proposal_id=proposal_id,
                symbol=symbol,
                strategy=strategy,
                verdict="REJECTED",
                requested_qty=requested_qty,
                approved_qty=0,
                reason=f"Compliance check failed: {exc}",
            )
            return decision, None

        # ── 3. Exit Orders Bypass Position Caps & Shrink ──────────────────────
        if is_exit:
            order_dict = {
                "order_id": f"ord_{uuid.uuid4().hex[:12]}",
                "symbol": symbol,
                "side": side,
                "qty": requested_qty,
                "price": price,
                "order_type": order_type,
                "product": product,
                "segment": segment,
                "leverage": leverage,
                "ts": int(time.time()),
            }
            signed_order = build_signed_order(order_dict)
            decision = self._record_decision(
                proposal_id=proposal_id,
                symbol=symbol,
                strategy=strategy,
                verdict="APPROVED",
                requested_qty=requested_qty,
                approved_qty=requested_qty,
                reason="Exit order approved",
            )
            return decision, signed_order

        # ── 3b. Per-Symbol Guard: No new entry if symbol has open position or pending order ──
        open_symbols = proposal.get("open_symbols")
        if open_symbols is not None:
            if symbol in open_symbols:
                decision = self._record_decision(
                    proposal_id=proposal_id,
                    symbol=symbol,
                    strategy=strategy,
                    verdict="REJECTED",
                    requested_qty=requested_qty,
                    approved_qty=0,
                    reason=f"Entry rejected: Symbol {symbol} already has an active open position or pending order",
                )
                return decision, None
        else:
            try:
                from core.data.db import get_db_session
                from core.data.models import Order, Position
                with get_db_session() as session:
                    has_open = session.query(Position).filter(
                        Position.symbol == symbol,
                        Position.is_open == True  # noqa: E712
                    ).first() is not None
                    has_pending = session.query(Order).filter(
                        Order.symbol == symbol,
                        Order.status.in_(["PENDING", "SUBMITTED", "TRIGGER_PENDING"])
                    ).first() is not None
                    if has_open or has_pending:
                        decision = self._record_decision(
                            proposal_id=proposal_id,
                            symbol=symbol,
                            strategy=strategy,
                            verdict="REJECTED",
                            requested_qty=requested_qty,
                            approved_qty=0,
                            reason=f"Entry rejected: Symbol {symbol} already has an active open position or pending order",
                        )
                        return decision, None
            except Exception as exc:
                logger.debug("Per-symbol DB check skipped/fallback: %s", exc)

        # ── 4. Open Positions Cap Check ───────────────────────────────────────
        try:
            self.caps.check_open_positions_limit(current_open_positions)
        except CapBreachError as exc:
            decision = self._record_decision(
                proposal_id=proposal_id,
                symbol=symbol,
                strategy=strategy,
                verdict="REJECTED",
                requested_qty=requested_qty,
                approved_qty=0,
                reason=str(exc),
            )
            return decision, None

        # ── 4a. Daily Trades Limit Check ──────────────────────────────────────
        current_daily_trades = int(proposal.get("current_daily_trades", 0))
        try:
            self.caps.check_daily_trades_limit(current_daily_trades)
        except CapBreachError as exc:
            decision = self._record_decision(
                proposal_id=proposal_id,
                symbol=symbol,
                strategy=strategy,
                verdict="REJECTED",
                requested_qty=requested_qty,
                approved_qty=0,
                reason=str(exc),
            )
            return decision, None

        # ── 4a2. Sector Budget Check ──────────────────────────────────────────
        sector_risk = float(proposal.get("sector_risk", 0.0))
        if sector_risk > 0 or proposal.get("check_sector_budget"):
            trade_risk = self.caps.calculate_trade_risk(requested_qty, price, sl)
            try:
                self.caps.check_sector_risk_budget(sector_risk, trade_risk, current_equity)
            except CapBreachError as exc:
                decision = self._record_decision(
                    proposal_id=proposal_id,
                    symbol=symbol,
                    strategy=strategy,
                    verdict="REJECTED",
                    requested_qty=requested_qty,
                    approved_qty=0,
                    reason=str(exc),
                )
                return decision, None

        # ── 4b. Account-Wide Exposure Check (P2) ─────────────────────────────
        # Margin constraint:  Σ(notional_i / leverage_i)  ≤ equity
        # Gross leverage:     Σ(notional_i)               ≤ MAX_LEVERAGE × equity
        new_notional = float(requested_qty) * price
        new_margin = new_notional / max(1.0, leverage)
        try:
            self.caps.check_account_exposure(
                existing_notional=open_positions_notional,
                existing_margin=open_positions_used_margin,
                new_notional=new_notional,
                new_margin=new_margin,
                equity=current_equity,
            )
        except CapBreachError as exc:
            decision = self._record_decision(
                proposal_id=proposal_id,
                symbol=symbol,
                strategy=strategy,
                verdict="REJECTED",
                requested_qty=requested_qty,
                approved_qty=0,
                reason=str(exc),
            )
            return decision, None

        # ── 5. Shrink-Before-Block Position Sizing ───────────────────────────
        max_risk_amount = self.caps.get_max_allowed_risk_amount(current_equity)
        verdict, approved_qty, shrink_reason = self.shrink(
            requested_qty=requested_qty,
            price=price,
            sl=sl,
            max_risk_amount=max_risk_amount,
            available_capital=available_cash,
            lot_size=1,
            leverage=leverage,
        )

        if verdict == "REJECTED":
            decision = self._record_decision(
                proposal_id=proposal_id,
                symbol=symbol,
                strategy=strategy,
                verdict="REJECTED",
                requested_qty=requested_qty,
                approved_qty=0,
                reason=shrink_reason,
            )
            return decision, None

        # ── 6. Build and Sign Order ───────────────────────────────────────────
        order_dict = {
            "order_id": f"ord_{uuid.uuid4().hex[:12]}",
            "symbol": symbol,
            "side": side,
            "qty": approved_qty,
            "price": price,
            "order_type": order_type,
            "product": product,
            "segment": segment,
            "leverage": leverage,
            "sl": proposal.get("sl"),
            "tp": proposal.get("tp"),
            "ts": int(time.time()),
        }
        signed_order = build_signed_order(order_dict)

        decision = self._record_decision(
            proposal_id=proposal_id,
            symbol=symbol,
            strategy=strategy,
            verdict=verdict,
            requested_qty=requested_qty,
            approved_qty=approved_qty,
            shrink_applied=(verdict == "SHRUNK"),
            reason=shrink_reason,
        )

        return decision, signed_order

    def _record_decision(
        self,
        proposal_id: str,
        symbol: str,
        strategy: str,
        verdict: str,
        requested_qty: int,
        approved_qty: int,
        shrink_applied: bool = False,
        reason: str | None = None,
    ) -> Decision:
        decision = Decision(
            proposal_id=proposal_id,
            symbol=symbol,
            strategy=strategy,
            verdict=verdict,
            requested_qty=requested_qty,
            approved_qty=approved_qty,
            shrink_applied=shrink_applied,
            reason=reason,
        )
        if self._db_available is False:
            return decision

        try:
            with get_db_session() as session:
                session.add(decision)
            self._db_available = True
        except Exception as exc:
            self._db_available = False
            logger.debug("Could not record decision in DB (offline/test mode): %s", exc)
        return decision
