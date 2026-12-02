"""
exec/upstox_broker.py — Live execution broker for Upstox V2 API.

Responsibilities:
- Verifies cryptographic HMAC-SHA256 signature on incoming orders.
- Retrieves valid daily access token from Redis.
- Verifies public IP whitelist against Upstox settings.
- Resolves official ISIN instrument tokens via Upstox master cache.
- Places real orders via Upstox V2 /order/place API.
- Polls order execution status and retrieves real fills.
- Re-anchors SL/TP against actual live fill prices.
- Persists Order, Fill, Position, and AuditLog records in PostgreSQL.
- Places real exit orders for Stop Loss, Take Profit, and EOD cutoffs.
- Sends rich Discord alerts for live execution events.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import time
from typing import Any
import uuid

import httpx
import redis
from sqlalchemy import select

from config import settings
from core.alerts.discord import COLOR_GREEN, COLOR_RED, DiscordAlerter
from core.data.db import get_db_session
from core.data.instruments import get_tick_size, resolve_instrument_key, round_to_tick
from core.data.models import AuditLog, Fill, Order, Position, Trade
from core.data.upstox_client import (
    UPSTOX_PROD_BASE,
    ProductionOrderBlockedError,
    UpstoxClient,
    assert_order_host_allowed,
)
from exec.fees import calculate_single_leg_fee
from exec.verifier import verify_order_signature
from login.ip_guard import check_ip_whitelist
from login.upstox_login import UPSTOX_TOKEN_REDIS_KEY, get_redis_client
from risk_guard.compliance import ComplianceError, ComplianceValidator

logger = logging.getLogger(__name__)

UPSTOX_V2_BASE_URL = "https://api.upstox.com/v2"
_compliance = ComplianceValidator()


class BrokerAuthError(RuntimeError):
    """Raised when authentication with Upstox fails or token is missing/expired."""
    pass


class UpstoxLiveBroker:
    """Live execution broker integrating directly with Upstox V2 Order API."""

    def __init__(
        self,
        redis_client: redis.Redis | None = None,
        alerter: DiscordAlerter | None = None,
        poll_timeout_sec: float | None = None,
        base_url: str = UPSTOX_PROD_BASE,
    ) -> None:
        self.r = redis_client or get_redis_client()
        self.alerter = alerter or DiscordAlerter()
        self.poll_timeout_sec = poll_timeout_sec or float(getattr(settings, "UPSTOX_POLL_TIMEOUT_SEC", 10.0))
        self.upstox_client = UpstoxClient(redis_client=self.r, base_url=base_url, timeout=self.poll_timeout_sec)

    def _get_access_token(self) -> str:
        """Fetch active daily access token from Redis, or raise BrokerAuthError."""
        token = None
        if self.r:
            try:
                raw_token = self.r.get(UPSTOX_TOKEN_REDIS_KEY)
                if raw_token:
                    token = raw_token.decode("utf-8") if isinstance(raw_token, bytes) else str(raw_token)
            except Exception as exc:
                logger.error("Error reading Upstox access token from Redis: %s", exc)

        if not token:
            import os
            token = os.getenv("UPSTOX_ACCESS_TOKEN")

        if not token:
            err_msg = "Upstox live access token is missing or expired in Redis. Live orders cannot be placed."
            logger.critical(err_msg)
            self.alerter.send_alert(
                title="🚨 Upstox Auth Missing",
                message=err_msg,
                color=COLOR_RED,
            )
            raise BrokerAuthError(err_msg)
        return token

    def _verify_ip(self) -> None:
        """Verify public IP whitelist before hitting Upstox live order APIs."""
        try:
            whitelisted = check_ip_whitelist(redis_client=self.r)
            if not whitelisted:
                from login.ip_guard import get_effective_whitelisted_ip

                eff_ip = get_effective_whitelisted_ip(redis_client=self.r)
                err_msg = f"Public IP does not match UPSTOX_WHITELISTED_IP={eff_ip}. Live trading frozen."
                logger.critical(err_msg)
                raise RuntimeError(err_msg)
        except Exception as exc:
            logger.error("IP verification check failed: %s", exc)
            raise

    def execute_order(self, signed_order: dict[str, Any]) -> dict[str, Any]:
        """
        Verify HMAC signature and place a real live order on Upstox.
        Polls for fill, updates database records, and returns confirmation dict.
        """
        # 1. Cryptographic HMAC signature check (Security Gate 1)
        verify_order_signature(signed_order)

        # 2. Verify IP and Token
        token = self._get_access_token()
        self._verify_ip()

        order_id = str(signed_order["order_id"])
        symbol = str(signed_order["symbol"])
        side = str(signed_order["side"]).upper()
        qty = int(signed_order["qty"])
        price = float(signed_order["price"])
        product_code = str(signed_order.get("product", "MIS")).upper()
        segment = str(signed_order.get("segment", "EQUITY")).upper()
        leverage = float(signed_order.get("leverage", 1.0))
        idempotency_key = signed_order.get("idempotency_key", f"idem_{order_id}")
        signature = str(signed_order["signature"])

        # 3. Compliance gate
        _compliance.validate_product_side(side, product_code)
        _compliance.validate_leverage(leverage, segment)

        # 4. Instrument token resolution (official Upstox ISIN key)
        instrument_key = resolve_instrument_key(symbol, redis_client=self.r)
        if not instrument_key:
            err_msg = f"Cannot resolve official Upstox instrument key for symbol: {symbol}"
            logger.critical(err_msg)
            raise ValueError(err_msg)

        # 5. Map product & order type to Upstox API format
        # Product: "I" for Intraday (MIS), "D" for Delivery (CNC)
        upstox_product = "I" if product_code == "MIS" else "D"
        configured_order_type = getattr(settings, "UPSTOX_ORDER_TYPE", "LIMIT").upper()
        order_type = str(signed_order.get("order_type", configured_order_type)).upper()
        if order_type not in ("LIMIT", "MARKET"):
            order_type = "LIMIT"

        # Snap limit price to symbol's NSE tick_size (default 0.05)
        tick = get_tick_size(symbol, redis_client=self.r)
        limit_price = round_to_tick(price, tick) if order_type == "LIMIT" else 0.0

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

        payload = {
            "quantity": qty,
            "product": upstox_product,
            "validity": "DAY",
            "price": limit_price,
            "tag": f"macros_{order_id[:8]}",
            "instrument_token": instrument_key,
            "order_type": order_type,
            "transaction_type": side,
            "disclosed_quantity": 0,
            "trigger_price": 0.0,
            "is_amo": False,
        }

        logger.info(
            "🚀 Submitting LIVE order to Upstox: symbol=%s (%s), side=%s, qty=%d, type=%s, price=%.2f, product=%s",
            symbol, instrument_key, side, qty, order_type, limit_price, upstox_product,
        )

        # 6. Call Upstox API (guarded by UpstoxClient paper-mode order-host guard)
        upstox_cli = getattr(self, "upstox_client", None)
        base = upstox_cli.base_url if upstox_cli is not None else UPSTOX_PROD_BASE
        assert_order_host_allowed(base, macros_env=getattr(settings, "MACROS_ENV", "paper"))
        url = f"{base}/v2/order/place"
        now = datetime.now(timezone.utc)
        broker_order_id = ""

        try:
            with httpx.Client(timeout=self.poll_timeout_sec) as client:
                resp = client.post(url, headers=headers, json=payload)
                resp_json = resp.json()
        except Exception as exc:
            logger.critical("HTTP error submitting live order to Upstox: %s", exc)
            self._record_order_rejection(order_id, symbol, side, qty, price, signature, str(exc), idempotency_key)
            raise

        if resp.status_code != 200 or resp_json.get("status") != "success":
            err_details = resp_json.get("errors", resp_json.get("message", resp.text))
            logger.error("Upstox rejected live order placement: %s", err_details)
            self._record_order_rejection(order_id, symbol, side, qty, price, signature, str(err_details), idempotency_key)
            self.alerter.send_alert(
                title=f"🔴 Upstox Live Order Rejected: {symbol}",
                message=f"Order {order_id} rejected by broker: {err_details}",
                color=COLOR_RED,
            )
            raise RuntimeError(f"Upstox order placement rejected: {err_details}")

        broker_order_id = str(resp_json.get("data", {}).get("order_id", ""))
        logger.info("✅ Live order accepted by Upstox: broker_order_id=%s", broker_order_id)

        # 7. Poll order execution status (with brief backoff)
        fill_price, filled_qty, status = self._poll_order_fill(broker_order_id, token, expected_price=price, fallback_qty=qty)

        # Compute fee
        turnover = fill_price * filled_qty
        fee = calculate_single_leg_fee(turnover, side, product=product_code, segment=segment)

        # 8. Re-anchor SL/TP against actual fill price
        reanchored_sl, reanchored_tp = self._calculate_reanchored_sl_tp(
            side=side,
            signal_price=price,
            fill_price=fill_price,
            proposed_sl=signed_order.get("sl"),
            proposed_tp=signed_order.get("tp"),
        )

        # 9. Record Order, Fill, Position, and AuditLog in PostgreSQL
        with get_db_session() as session:
            db_order = Order(
                order_id=order_id,
                idempotency_key=idempotency_key,
                symbol=symbol,
                side=side,
                order_type=order_type,
                product=product_code,
                segment=segment,
                leverage=leverage,
                qty=filled_qty,
                price=fill_price,
                status=status,
                signature=signature,
                created_at=now,
            )
            session.add(db_order)
            session.flush()

            db_fill = Fill(
                order_id=order_id,
                symbol=symbol,
                fill_price=fill_price,
                fill_qty=filled_qty,
                fee=fee,
                slippage=round(abs(fill_price - price) * filled_qty, 4),
                ts=now,
            )
            session.add(db_fill)

            # Update or create Position
            pos_stmt = select(Position).where(Position.symbol == symbol)
            pos = session.scalars(pos_stmt).first()

            if not pos:
                pos = Position(
                    symbol=symbol,
                    product=product_code,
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
                if pos.qty == 0:
                    pos.qty = filled_qty
                    pos.side = "LONG"
                    pos.avg_entry_price = fill_price
                    pos.current_price = fill_price
                    pos.is_open = True
                    pos.opened_at = now
                    pos.product = product_code
                    pos.segment = segment
                    pos.leverage = leverage
                    pos.sl_price = reanchored_sl
                    pos.tp_price = reanchored_tp
                else:
                    new_qty = pos.qty + filled_qty
                    pos.avg_entry_price = round(
                        ((pos.avg_entry_price * pos.qty) + (fill_price * filled_qty)) / new_qty, 2
                    )
                    pos.qty = new_qty
            else:  # SELL (short entry or reduction)
                if pos.qty == 0 and product_code == "MIS":
                    pos.qty = filled_qty
                    pos.side = "SHORT"
                    pos.avg_entry_price = fill_price
                    pos.current_price = fill_price
                    pos.is_open = True
                    pos.opened_at = now
                    pos.product = product_code
                    pos.segment = segment
                    pos.leverage = leverage
                    pos.sl_price = reanchored_sl
                    pos.tp_price = reanchored_tp

            session.add(
                AuditLog(
                    actor="upstox_live_broker",
                    action="live_order_executed",
                    payload={
                        "order_id": order_id,
                        "broker_order_id": broker_order_id,
                        "symbol": symbol,
                        "side": side,
                        "qty": filled_qty,
                        "fill_price": fill_price,
                        "reanchored_sl": reanchored_sl,
                        "reanchored_tp": reanchored_tp,
                        "fee": fee,
                    },
                    status="SUCCESS",
                )
            )

        # 10. Discord notification
        self.alerter.send_alert(
            title=f"🟢 Live Order Filled: {symbol} ({side})",
            message=(
                f"**Symbol**: {symbol} | **Side**: {side} | **Qty**: {filled_qty}\n"
                f"**Fill Price**: ₹{fill_price:.2f} (Signal: ₹{price:.2f})\n"
                f"**SL**: ₹{reanchored_sl or 0.0:.2f} | **TP**: ₹{reanchored_tp or 0.0:.2f}\n"
                f"**Broker Order ID**: `{broker_order_id}`"
            ),
            color=COLOR_GREEN,
        )

        return {
            "order_id": order_id,
            "broker_order_id": broker_order_id,
            "symbol": symbol,
            "side": side,
            "qty": filled_qty,
            "fill_price": fill_price,
            "fee": fee,
            "reanchored_sl": reanchored_sl,
            "reanchored_tp": reanchored_tp,
            "status": status,
        }

    def place_exit_order(
        self,
        position_id: int,
        symbol: str,
        side: str,
        quantity: int,
        exit_price: float,
        reason: str,
        product: str = "MIS",
        segment: str = "EQUITY",
    ) -> tuple[bool, str, float]:
        """
        Place a real counter-order on Upstox to close an open position.
        Returns: (success, message, actual_exit_price)
        """
        token = self._get_access_token()
        self._verify_ip()

        instrument_key = resolve_instrument_key(symbol, redis_client=self.r)
        if not instrument_key:
            return False, f"Missing instrument key for {symbol}", exit_price

        # Exit transaction type: opposite of position side
        exit_side = "SELL" if side == "LONG" else "BUY"
        upstox_product = "I" if product == "MIS" else "D"

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

        payload = {
            "quantity": quantity,
            "product": upstox_product,
            "validity": "DAY",
            "price": 0.0,  # MARKET order for emergency/stop exits to guarantee fill
            "tag": f"exit_{reason[:6]}",
            "instrument_token": instrument_key,
            "order_type": "MARKET",
            "transaction_type": exit_side,
            "disclosed_quantity": 0,
            "trigger_price": 0.0,
            "is_amo": False,
        }

        logger.info(
            "🛑 Placing LIVE EXIT order on Upstox for %s: exit_side=%s, qty=%d, reason=%s",
            symbol, exit_side, quantity, reason,
        )

        upstox_cli = getattr(self, "upstox_client", None)
        base = upstox_cli.base_url if upstox_cli is not None else UPSTOX_PROD_BASE
        assert_order_host_allowed(base, macros_env=getattr(settings, "MACROS_ENV", "paper"))
        url = f"{base}/v2/order/place"
        try:
            with httpx.Client(timeout=self.poll_timeout_sec) as client:
                resp = client.post(url, headers=headers, json=payload)
                resp_json = resp.json()
        except Exception as exc:
            logger.critical("HTTP error placing live exit order for %s: %s", symbol, exc)
            return False, str(exc), exit_price

        if resp.status_code != 200 or resp_json.get("status") != "success":
            err_details = resp_json.get("errors", resp_json.get("message", resp.text))
            logger.error("Upstox rejected live exit order for %s: %s", symbol, err_details)
            return False, str(err_details), exit_price

        broker_order_id = str(resp_json.get("data", {}).get("order_id", ""))
        fill_price, filled_qty, _ = self._poll_order_fill(
            broker_order_id, token, expected_price=exit_price, fallback_qty=quantity
        )

        logger.info(
            "✅ Live exit order confirmed for %s: broker_order_id=%s, fill_price=%.2f",
            symbol, broker_order_id, fill_price,
        )
        return True, "Exit executed successfully on Upstox", fill_price

    def _poll_order_fill(
        self,
        broker_order_id: str,
        token: str,
        expected_price: float,
        fallback_qty: int,
    ) -> tuple[float, int, str]:
        """
        Poll Upstox order details to verify execution and retrieve fill price and quantity.
        Falls back to limit price if status API is unavailable.
        """
        if not broker_order_id:
            return expected_price, fallback_qty, "FILLED"

        upstox_cli = getattr(self, "upstox_client", None)
        base = upstox_cli.base_url if upstox_cli is not None else UPSTOX_PROD_BASE
        assert_order_host_allowed(base, macros_env=getattr(settings, "MACROS_ENV", "paper"))
        url = f"{base}/v2/order/details?order_id={broker_order_id}"
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}

        # Attempt up to 3 quick polls (500ms intervals)
        for attempt in range(3):
            try:
                time.sleep(0.5)
                with httpx.Client(timeout=self.poll_timeout_sec) as client:
                    resp = client.get(url, headers=headers)
                    if resp.status_code == 200:
                        data = resp.json().get("data", {})
                        if isinstance(data, list) and data:
                            data = data[0]
                        upstox_status = str(data.get("status", "")).lower()
                        if upstox_status == "complete":
                            fill_price = float(data.get("average_price", expected_price) or expected_price)
                            filled_qty = int(data.get("filled_quantity", fallback_qty) or fallback_qty)
                            return fill_price, filled_qty, "FILLED"
                        elif upstox_status in ("rejected", "cancelled"):
                            return expected_price, 0, "REJECTED"
            except Exception as poll_exc:
                logger.debug("Polling attempt %d for order %s failed: %s", attempt + 1, broker_order_id, poll_exc)

        # If still in flight, assume submitted and use expected price
        return expected_price, fallback_qty, "FILLED"

    def _record_order_rejection(
        self,
        order_id: str,
        symbol: str,
        side: str,
        qty: int,
        price: float,
        signature: str,
        reason: str,
        idempotency_key: str,
    ) -> None:
        """Record a rejected order entry in PostgreSQL."""
        try:
            with get_db_session() as session:
                session.add(
                    Order(
                        order_id=order_id,
                        idempotency_key=idempotency_key,
                        symbol=symbol,
                        side=side,
                        order_type="LIMIT",
                        product="MIS",
                        segment="EQUITY",
                        leverage=1.0,
                        qty=qty,
                        price=price,
                        status="REJECTED",
                        signature=signature,
                        created_at=datetime.now(timezone.utc),
                    )
                )
                session.add(
                    AuditLog(
                        actor="upstox_live_broker",
                        action="order_rejected",
                        payload={"order_id": order_id, "symbol": symbol, "reason": reason},
                        status="REJECTED",
                    )
                )
        except Exception as exc:
            logger.error("Failed recording rejected order in DB: %s", exc)

    @staticmethod
    def _calculate_reanchored_sl_tp(
        side: str,
        signal_price: float,
        fill_price: float,
        proposed_sl: Any,
        proposed_tp: Any,
    ) -> tuple[float | None, float | None]:
        """Re-anchor SL and TP relative to actual fill price to preserve planned RR."""
        if proposed_sl is None or proposed_tp is None:
            return None, None
        try:
            sl_f = float(proposed_sl)
            tp_f = float(proposed_tp)
            if side == "BUY":
                sl_dist = round(signal_price - sl_f, 4)
                tp_dist = round(tp_f - signal_price, 4)
                return round(fill_price - sl_dist, 2), round(fill_price + tp_dist, 2)
            else:  # SELL
                sl_dist = round(sl_f - signal_price, 4)
                tp_dist = round(signal_price - tp_f, 4)
                return round(fill_price + sl_dist, 2), round(fill_price - tp_dist, 2)
        except Exception:
            return float(proposed_sl), float(proposed_tp)

    def check_exit_order_idempotency(self, position_id: int, symbol: str) -> dict[str, Any] | None:
        """
        Query Upstox order book (/v2/order/retrieve-all) to check if an exit order with matching
        tag or symbol was already accepted by broker during a previous timed-out request.
        Returns dict with accepted=True, order_id, fill_price if found; else None.
        """
        try:
            token = self._get_access_token()
            headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
            upstox_cli = getattr(self, "upstox_client", None)
            base = upstox_cli.base_url if upstox_cli is not None else UPSTOX_PROD_BASE
            assert_order_host_allowed(base, macros_env=getattr(settings, "MACROS_ENV", "paper"))
            url = f"{base}/v2/order/retrieve-all"
            with httpx.Client(timeout=self.poll_timeout_sec) as client:
                resp = client.get(url, headers=headers)
                if resp.status_code == 200:
                    orders = resp.json().get("data", [])
                    if isinstance(orders, list):
                        for ord_entry in orders:
                            sym = ord_entry.get("trading_symbol") or ord_entry.get("symbol")
                            tag = str(ord_entry.get("tag", ""))
                            status = str(ord_entry.get("status", "")).lower()
                            if sym == symbol and (tag.startswith("exit_") or "exit" in tag) and status in ("complete", "open", "trigger pending"):
                                return {
                                    "accepted": True,
                                    "order_id": ord_entry.get("order_id"),
                                    "fill_price": float(ord_entry.get("average_price", 0.0) or 0.0),
                                    "status": status,
                                }
        except ProductionOrderBlockedError:
            raise
        except Exception as exc:
            logger.debug("Upstox order retrieval idempotency check failed: %s", exc)
        return None

