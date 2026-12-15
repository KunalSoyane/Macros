"""
exec/paper_broker.py — Simulated paper execution engine and ledger manager.

Responsibilities:
- Verifies HMAC signature before executing any order.
- Applies realistic slippage and exact transaction fees.
- Phase 9: CNC/CRYPTO compliance gate, liquidation price calculation,
  segment-aware fee schedule.
- Updates positions, trades, orders, and fills in PostgreSQL.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any
import uuid

import json

from sqlalchemy import select

from config import settings
from core.crypto.liquidation import LeverageViolation, calculate_liquidation
from core.data.db import get_db_session
from core.data.models import AuditLog, Fill, Order, Position, Trade
from exec.fees import calculate_single_leg_fee
from exec.verifier import verify_order_signature
from risk_guard.compliance import ComplianceError, ComplianceValidator

try:
    from login.upstox_login import get_redis_client as _get_redis
except Exception:
    _get_redis = None  # type: ignore[assignment]

try:
    from core.alerts.discord import COLOR_GREEN, COLOR_RED, DiscordAlerter
except ImportError:
    COLOR_GREEN = 0x2ECC71
    COLOR_RED = 0xE74C3C

    class DiscordAlerter:  # type: ignore[no-redef]
        def send_alert(self, *args: Any, **kwargs: Any) -> bool:
            return False

logger = logging.getLogger(__name__)

_compliance = ComplianceValidator()


class PaperBroker:
    """Manages paper order execution, fills, and ledger persistence."""

    def __init__(self, slippage_pct: float = 0.0005, alerter: DiscordAlerter | None = None) -> None:
        """
        :param slippage_pct: Realistic market slippage (0.05% default).
        """
        self.slippage_pct = slippage_pct
        self.alerter = alerter or DiscordAlerter()

    def execute_order(self, signed_order: dict[str, Any]) -> dict[str, Any]:
        """
        Verify signature and execute paper order.
        Returns fill confirmation dictionary.
        """
        # 1. Cryptographic HMAC signature check (Security Gate 1)
        verify_order_signature(signed_order)

        order_id = str(signed_order["order_id"])
        symbol = str(signed_order["symbol"])
        side = str(signed_order["side"]).upper()
        qty = int(signed_order["qty"])
        price = float(signed_order["price"])
        product = str(signed_order.get("product", "MIS")).upper()
        segment = str(signed_order.get("segment", "EQUITY")).upper()
        leverage = float(signed_order.get("leverage", 1.0))
        order_type = str(signed_order.get("order_type", "MARKET")).upper()
        idempotency_key = signed_order.get("idempotency_key", f"idem_{order_id}")
        signature = str(signed_order["signature"])

        # 2. Phase 9 Compliance Gate: CNC short + crypto leverage cap
        try:
            _compliance.validate_product_side(side, product)
            _compliance.validate_leverage(leverage, segment)
        except ComplianceError as exc:
            logger.warning("Compliance rejection for order %s: %s", order_id, exc)
            raise

        # 3. Calculate slippage and execution price
        if side == "BUY":
            fill_price = round(price * (1.0 + self.slippage_pct), 2)
        else:
            fill_price = round(price * (1.0 - self.slippage_pct), 2)
        slippage_amt = round(abs(fill_price - price) * qty, 4)

        # B1: Re-anchor SL/TP to actual fill price to preserve planned RR.
        # The proposal SL/TP were computed against the entry signal price.
        # After slippage, the fill price is higher (BUY) or lower (SELL), so
        # keeping the original SL/TP would compress the actual RR.
        # Re-anchoring: sl_dist and tp_dist are preserved; SL and TP shift by
        # the same amount as the slippage so RR stays at the planned ratio.
        proposed_sl: float | None = None
        proposed_tp: float | None = None
        reanchored_sl: float | None = None
        reanchored_tp: float | None = None
        if signed_order.get("sl") is not None and signed_order.get("tp") is not None:
            proposed_sl = float(signed_order["sl"])
            proposed_tp = float(signed_order["tp"])
            if side == "BUY":
                sl_dist = round(price - proposed_sl, 4)
                tp_dist = round(proposed_tp - price, 4)
                reanchored_sl = round(fill_price - sl_dist, 2)
                reanchored_tp = round(fill_price + tp_dist, 2)
            else:  # SELL
                sl_dist = round(proposed_sl - price, 4)
                tp_dist = round(price - proposed_tp, 4)
                reanchored_sl = round(fill_price + sl_dist, 2)
                reanchored_tp = round(fill_price - tp_dist, 2)
            logger.info(
                "B1 SL/TP re-anchor %s: proposed sl=%.2f tp=%.2f (vs entry %.2f) → "
                "re-anchored sl=%.2f tp=%.2f (vs fill %.2f, slippage=%.4f%%)",
                symbol, proposed_sl, proposed_tp, price,
                reanchored_sl, reanchored_tp, fill_price,
                self.slippage_pct * 100,
            )

        # 4. Calculate fees (segment-aware: CRYPTO uses CoinDCX fee schedule)
        turnover = fill_price * qty
        fee = calculate_single_leg_fee(turnover, side, product=product, segment=segment)

        # 5. Phase 9: Compute liquidation price for CRYPTO leveraged positions
        liquidation_price: float | None = None
        margin_used: float = 0.0
        if segment == "CRYPTO" and side == "BUY" and leverage > 1.0:
            try:
                liq_info = calculate_liquidation(
                    entry_price=fill_price,
                    qty=float(qty),
                    leverage=leverage,
                    side="LONG",
                )
                liquidation_price = liq_info.liquidation_price
                margin_used = liq_info.margin_used
            except LeverageViolation as exc:
                raise ComplianceError(str(exc)) from exc

        now = datetime.now(timezone.utc)

        with get_db_session() as session:
            # 6. Record Order in DB
            db_order = Order(
                order_id=order_id,
                idempotency_key=idempotency_key,
                symbol=symbol,
                side=side,
                order_type=order_type,
                product=product,
                segment=segment,
                leverage=leverage,
                qty=qty,
                price=fill_price,
                status="FILLED",
                signature=signature,
                created_at=now,
            )
            session.add(db_order)
            session.flush()

            # 7. Record Fill in DB
            db_fill = Fill(
                order_id=order_id,
                symbol=symbol,
                fill_price=fill_price,
                fill_qty=qty,
                fee=fee,
                slippage=slippage_amt,
                ts=now,
            )
            session.add(db_fill)

            # 8. Update Position & Ledger
            pos_stmt = select(Position).where(Position.symbol == symbol)
            pos = session.scalars(pos_stmt).first()

            if not pos:
                pos = Position(
                    symbol=symbol,
                    product=product,
                    segment=segment,
                    qty=0,
                    side="FLAT",
                    leverage=leverage,
                    avg_entry_price=0.0,
                    current_price=fill_price,
                    unrealized_pnl=0.0,
                    realized_pnl=0.0,
                    is_open=False,
                    updated_at=now,
                )
                session.add(pos)
                session.flush()

            if side == "BUY":
                if not pos.is_open or pos.qty == 0 or pos.side == "FLAT":
                    # New LONG position
                    pos.qty = qty
                    pos.side = "LONG"
                    pos.avg_entry_price = fill_price
                    pos.current_price = fill_price
                    pos.is_open = True
                    pos.opened_at = now
                    pos.product = product
                    pos.segment = segment
                    pos.leverage = leverage
                    if signed_order.get("sl") is not None:
                        # B1: Use re-anchored SL (fill-price-relative) if available
                        pos.sl_price = reanchored_sl if reanchored_sl is not None else float(signed_order["sl"])
                    if signed_order.get("tp") is not None:
                        # B1: Use re-anchored TP (fill-price-relative) if available
                        pos.tp_price = reanchored_tp if reanchored_tp is not None else float(signed_order["tp"])
                    # Crypto-specific fields
                    if segment == "CRYPTO":
                        pos.liquidation_price = liquidation_price
                        pos.margin_used = margin_used
                    logger.info(
                        "Position opened: %s %s qty=%d entry=%.4f sl=%s tp=%s",
                        symbol, pos.side, pos.qty, pos.avg_entry_price, pos.sl_price, pos.tp_price,
                    )
                elif pos.side == "SHORT":
                    # Closing or reducing SHORT position
                    closing_qty = min(pos.qty, qty)
                    gross_pnl = round((pos.avg_entry_price - fill_price) * closing_qty, 2)
                    net_pnl = round(gross_pnl - fee, 2)
                    pos.realized_pnl = round(pos.realized_pnl + net_pnl, 2)
                    pos.qty -= closing_qty

                    if pos.qty == 0:
                        pos.side = "FLAT"
                        pos.is_open = False
                        pos.liquidation_price = None
                        pos.margin_used = 0.0
                        logger.info("Position closed: %s side=SHORT net_pnl=%.2f", symbol, net_pnl)

                    # Record Trade
                    trade = Trade(
                        trade_id=f"trd_{uuid.uuid4().hex[:12]}",
                        symbol=symbol,
                        product=product,
                        segment=segment,
                        side="SHORT",
                        qty=closing_qty,
                        leverage=leverage,
                        entry_price=pos.avg_entry_price,
                        exit_price=fill_price,
                        liquidation_price=pos.liquidation_price,
                        gross_pnl=gross_pnl,
                        fees=fee,
                        net_pnl=net_pnl,
                        exit_reason="MANUAL",
                        entry_ts=pos.updated_at,
                        exit_ts=now,
                    )
                    session.add(trade)
                else:
                    # Add to existing LONG position
                    new_qty = pos.qty + qty
                    pos.avg_entry_price = round(
                        ((pos.avg_entry_price * pos.qty) + (fill_price * qty)) / new_qty, 2
                    )
                    pos.qty = new_qty
            else:  # SELL
                if not pos.is_open or pos.qty == 0 or pos.side == "FLAT":
                    # New SHORT position (intraday MIS or crypto)
                    pos.qty = qty
                    pos.side = "SHORT"
                    pos.avg_entry_price = fill_price
                    pos.current_price = fill_price
                    pos.is_open = True
                    pos.opened_at = now
                    pos.product = product
                    pos.segment = segment
                    pos.leverage = leverage
                    if signed_order.get("sl") is not None:
                        # B1: Use re-anchored SL (fill-price-relative) if available
                        pos.sl_price = reanchored_sl if reanchored_sl is not None else float(signed_order["sl"])
                    if signed_order.get("tp") is not None:
                        # B1: Use re-anchored TP (fill-price-relative) if available
                        pos.tp_price = reanchored_tp if reanchored_tp is not None else float(signed_order["tp"])
                    # Crypto-specific fields
                    if segment == "CRYPTO":
                        pos.liquidation_price = liquidation_price
                        pos.margin_used = margin_used
                    logger.info(
                        "Position opened: %s %s qty=%d entry=%.4f sl=%s tp=%s",
                        symbol, pos.side, pos.qty, pos.avg_entry_price, pos.sl_price, pos.tp_price,
                    )
                elif pos.side == "LONG":
                    # Closing or reducing LONG position
                    closing_qty = min(pos.qty, qty)
                    gross_pnl = round((fill_price - pos.avg_entry_price) * closing_qty, 2)
                    net_pnl = round(gross_pnl - fee, 2)
                    pos.realized_pnl = round(pos.realized_pnl + net_pnl, 2)
                    pos.qty -= closing_qty

                    if pos.qty == 0:
                        pos.side = "FLAT"
                        pos.is_open = False
                        pos.liquidation_price = None
                        pos.margin_used = 0.0
                        logger.info("Position closed: %s side=LONG net_pnl=%.2f", symbol, net_pnl)

                    # Record Trade
                    trade = Trade(
                        trade_id=f"trd_{uuid.uuid4().hex[:12]}",
                        symbol=symbol,
                        product=product,
                        segment=segment,
                        side="LONG",
                        qty=closing_qty,
                        leverage=leverage,
                        entry_price=pos.avg_entry_price,
                        exit_price=fill_price,
                        liquidation_price=pos.liquidation_price,
                        gross_pnl=gross_pnl,
                        fees=fee,
                        net_pnl=net_pnl,
                        exit_reason="MANUAL",
                        entry_ts=pos.updated_at,
                        exit_ts=now,
                    )
                    session.add(trade)
                else:
                    # Add to existing SHORT position
                    new_qty = pos.qty + qty
                    pos.avg_entry_price = round(
                        ((pos.avg_entry_price * pos.qty) + (fill_price * qty)) / new_qty, 2
                    )
                    pos.qty = new_qty

            pos.updated_at = now

            # Audit record
            session.add(
                AuditLog(
                    actor="paper_broker",
                    action="order_filled",
                    payload={
                        "order_id": order_id,
                        "symbol": symbol,
                        "side": side,
                        "product": product,
                        "segment": segment,
                        "leverage": leverage,
                        "fill_price": fill_price,
                        "fee": fee,
                        "liquidation_price": liquidation_price,
                    },
                    status="SUCCESS",
                )
            )

        # Note: PaperBroker strictly records ledger entries (Order, Fill, Position, Trade)
        # and NEVER writes synthetic market data to Redis candles:5m:{symbol}.
        # Market price feeds are solely maintained by the real market data ingestion loop.

        logger.info(
            "Paper order %s filled: %s %d %s @ %.4f (fee=%.2f, slippage=%.4f, seg=%s, lev=%.1fx, liq=%s)",
            order_id,
            side,
            qty,
            symbol,
            fill_price,
            fee,
            slippage_amt,
            segment,
            leverage,
            f"{liquidation_price:.4f}" if liquidation_price else "N/A",
        )

        # Dispatch Discord Notification for executed order
        try:
            if side == "BUY":
                # B1: Show re-anchored SL/TP in notification (actual levels that will be monitored)
                sl_val = reanchored_sl if reanchored_sl is not None else signed_order.get("sl")
                tp_val = reanchored_tp if reanchored_tp is not None else signed_order.get("tp")
                sl_str = f"₹{float(sl_val):,.2f}" if sl_val is not None else "N/A"
                tp_str = f"₹{float(tp_val):,.2f}" if tp_val is not None else "N/A"
                self.alerter.send_alert(
                    title=f"🟢 BUY ORDER EXECUTED — {symbol}",
                    description=(
                        f"**Action:** BUY\n"
                        f"**Stock:** {symbol} ({qty} shares)\n"
                        f"**Fill Price:** ₹{fill_price:,.2f}\n"
                        f"**Total Turnover:** ₹{turnover:,.2f}\n"
                        f"**Stop Loss:** {sl_str}\n"
                        f"**Take Profit:** {tp_str}\n"
                        f"**Fee Estimate:** ₹{fee:.2f}"
                    ),
                    color=COLOR_GREEN,
                    fields=[
                        {"name": "Product", "value": product, "inline": True},
                        {"name": "Segment", "value": segment, "inline": True},
                        {"name": "Leverage", "value": f"{leverage:.1f}x", "inline": True},
                    ],
                )
            elif side == "SELL":
                self.alerter.send_alert(
                    title=f"🔴 SELL ORDER EXECUTED — {symbol}",
                    description=(
                        f"**Action:** SELL\n"
                        f"**Stock:** {symbol} ({qty} shares)\n"
                        f"**Fill Price:** ₹{fill_price:,.2f}\n"
                        f"**Total Turnover:** ₹{turnover:,.2f}\n"
                        f"**Fee:** ₹{fee:.2f}"
                    ),
                    color=COLOR_RED,
                    fields=[
                        {"name": "Product", "value": product, "inline": True},
                        {"name": "Segment", "value": segment, "inline": True},
                    ],
                )
        except Exception as alert_exc:
            logger.debug("Failed to dispatch Discord order alert: %s", alert_exc)

        return {
            "order_id": order_id,
            "status": "FILLED",
            "symbol": symbol,
            "side": side,
            "product": product,
            "segment": segment,
            "leverage": leverage,
            "fill_price": fill_price,
            "fill_qty": qty,
            "fee": fee,
            "slippage": slippage_amt,
            "liquidation_price": liquidation_price,
            "margin_used": margin_used,
            "ts": now.isoformat(),
            # B1: Re-anchored SL/TP levels stored for the position monitor
            "sl_price": reanchored_sl,
            "tp_price": reanchored_tp,
        }
