"""
exec/position_manager.py — 30-Second Position Manager (Sniper) for Macros.

Continuously tracks open positions every 30 seconds to:
1. Detect and execute Take Profit (TP) and Stop Loss (SL) hits using live prices and bar High/Low.
2. Dynamically trail Stop Loss (preserves model target TP without shrinking it).
3. Handle market hours (9:15-15:30 IST for Indian Equities; 24/7 for Crypto).
4. Auto-square off intraday MIS equity positions at EOD cutoff (15:15 / 15:20 IST).
5. Listen for emergency flags (shutdown.flag and panic.flag / Redis kill switch).
6. Clean up zombie positions from previous calendar days.
7. Send rich Discord alerts and append to persistent rotating log.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
from datetime import datetime, time as dt_time, timedelta, timezone
from typing import Any, Tuple

try:
    from concurrent_log_handler import ConcurrentRotatingFileHandler as RotatingFileHandler
except ImportError:
    from logging.handlers import RotatingFileHandler

import redis
from sqlalchemy import select

from config import settings

try:
    from core.alerts.discord import COLOR_AMBER, COLOR_GREEN, COLOR_RED, DiscordAlerter
except ImportError:
    COLOR_GREEN = 0x2ECC71
    COLOR_AMBER = 0xF39C12
    COLOR_RED = 0xE74C3C

    class DiscordAlerter:  # type: ignore[no-redef]
        def send_alert(self, *args: Any, **kwargs: Any) -> bool:
            return False
from core.crypto.liquidation import LiquidationInfo, is_liquidated, MAINTENANCE_MARGIN_RATE
from core.data.db import get_db_session
from core.data.models import AuditLog, Candle, Instrument, Position, Trade
from core.strategies.sizing import derive_dynamic_sl_tp
from exec.fees import calculate_single_leg_fee
from exec.paper_broker import PaperBroker
from login.upstox_login import get_redis_client
from risk_guard.killswitch import KILLSWITCH_REDIS_KEY, KillSwitchMonitor

# ─── Timezone and Root Configuration ──────────────────────────────────────────
IST = timezone(timedelta(hours=5, minutes=30))
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHUTDOWN_FLAG = os.path.join(PROJECT_ROOT, "shutdown.flag")
PANIC_FLAG = os.path.join(PROJECT_ROOT, "panic.flag")

# ─── Logging Setup ────────────────────────────────────────────────────────────
formatter = logging.Formatter("%(asctime)s [%(levelname)s] [Sniper] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")


def _sniper_ist_converter(*args: Any) -> time.struct_time:
    ts = args[-1] if args and isinstance(args[-1], (int, float)) else time.time()
    return datetime.fromtimestamp(ts, tz=IST).timetuple()


formatter.converter = _sniper_ist_converter

log = logging.getLogger("KronosSniper")
log.setLevel(logging.INFO)
# Bug 2 fix: prevent propagation to root logger to avoid double logging
log.propagate = False

if not log.handlers:
    from utils.logging_filter import JSONFormatter, SecretRedactionFilter

    redaction_filter = SecretRedactionFilter()

    stream_h = logging.StreamHandler(sys.stdout)
    stream_h.setFormatter(JSONFormatter(service_name="exec"))
    stream_h.addFilter(redaction_filter)
    log.addHandler(stream_h)

    # Optional persistent rotating file logging (falls back gracefully if directory is non-writable)
    for candidate_path in [
        os.path.join(PROJECT_ROOT, "kronos.log"),
        os.path.join("/tmp", "kronos.log"),
    ]:
        try:
            file_h = RotatingFileHandler(
                candidate_path, maxBytes=5 * 1024 * 1024, backupCount=2, encoding="utf-8"
            )
            file_h.setFormatter(formatter)
            file_h.addFilter(redaction_filter)
            log.addHandler(file_h)
            break
        except (PermissionError, OSError):
            continue

# ─── SL Tiering Configuration ────────────────────────────────────────────────
DEFAULT_SL_TIERING: dict[str, dict[str, float]] = {
    "DEFAULT": {"SL_MULT": 1.0},
    "RELIANCE": {"SL_MULT": 1.0},
    "TCS": {"SL_MULT": 1.0},
    "INFY": {"SL_MULT": 1.0},
    "HDFCBANK": {"SL_MULT": 1.0},
    "BTCUSDT": {"SL_MULT": 1.5},
}


class PositionManager:
    """Tracks live position prices every 30s and enforces SL/TP, trailing stops, and cutoffs."""

    def __init__(
        self,
        redis_client: redis.Redis | None = None,
        alerter: DiscordAlerter | None = None,
        broker: Any | None = None,
    ) -> None:
        self.r = redis_client or get_redis_client()
        self.alerter = alerter or DiscordAlerter()
        if broker is not None:
            self.broker = broker
        else:
            from exec.broker_factory import get_broker
            self.broker = get_broker(redis_client=self.r, alerter=self.alerter)
        self.killswitch = KillSwitchMonitor(redis_client=self.r)
        self.sl_tiering = DEFAULT_SL_TIERING

    # ─────────────────────────────────────────────────────────────────────────
    # Execution Wrapper with Retry and Exponential Backoff
    # ─────────────────────────────────────────────────────────────────────────
    def execute_with_retry(
        self,
        position_id: int,
        symbol: str,
        side: str,
        quantity: int,
        exit_price: float,
        reason: str,
        product: str = "MIS",
        segment: str = "EQUITY",
        leverage: float = 1.0,
        max_retries: int = 3,
    ) -> Tuple[bool, str, float]:
        """
        Hardened execution wrapper with exponential backoff.
        Executes order via PaperBroker / DB, records fill, trade, and audit log.
        Returns: (success, message, final_exit_price)
        """
        msg = "Execution failed: No attempts made."

        for attempt in range(max_retries):
            if os.path.exists(SHUTDOWN_FLAG):
                return False, "Shutdown flag detected during retry", 0.0

            try:
                now_utc = datetime.now(timezone.utc)
                with get_db_session() as session:
                    stmt = select(Position).where(Position.id == position_id)
                    pos = session.scalars(stmt).first()
                    if not pos or not pos.is_open:
                        return True, "Position already closed", exit_price

                    # In live mode, execute the counter-order on Upstox first
                    if getattr(settings, "MACROS_ENV", "paper") == "live" and hasattr(self.broker, "place_exit_order"):
                        ok, exit_msg, live_exit_price = self.broker.place_exit_order(
                            position_id=position_id,
                            symbol=symbol,
                            side=side,
                            quantity=quantity,
                            exit_price=exit_price,
                            reason=reason,
                            product=product,
                            segment=segment,
                        )
                        if not ok:
                            msg = f"Live exit order failed at broker: {exit_msg}"
                            log.error("Live exit failed at broker for %s: %s (attempt %d/%d)", symbol, exit_msg, attempt + 1, max_retries)
                            if attempt < max_retries - 1:
                                time.sleep((attempt + 1) * 2)
                                continue
                            else:
                                self.alerter.send_alert(
                                    title=f"🚨 CRITICAL: Live Exit Order Failed for {symbol}",
                                    message=f"Position #{position_id} {symbol} could not be closed at broker after {max_retries} attempts: {exit_msg}",
                                    color=COLOR_RED,
                                )
                                return False, msg, exit_price
                        exit_price = live_exit_price

                    # Compute fee & PnL
                    turnover = exit_price * quantity
                    fee = calculate_single_leg_fee(turnover, side, product=product, segment=segment)

                    if pos.side == "LONG":
                        gross_pnl = round((exit_price - pos.avg_entry_price) * quantity, 2)
                    else:
                        gross_pnl = round((pos.avg_entry_price - exit_price) * quantity, 2)

                    if reason == "LIQUIDATION":
                        gross_pnl = -float(getattr(pos, "margin_used", 0.0) or 0.0)

                    net_pnl = round(gross_pnl - fee, 2)

                    # Update position to FLAT
                    pos.realized_pnl = round(pos.realized_pnl + net_pnl, 2)
                    pos.is_open = False
                    pos.qty = 0
                    pos.side = "FLAT"
                    pos.liquidation_price = None
                    pos.margin_used = 0.0
                    pos.updated_at = now_utc

                    # Record Trade
                    trade = Trade(
                        trade_id=f"trd_{int(time.time())}_{symbol}",
                        symbol=symbol,
                        product=product,
                        segment=segment,
                        side="LONG" if pos.side == "LONG" else "SHORT",
                        qty=quantity,
                        leverage=leverage,
                        entry_price=pos.avg_entry_price,
                        exit_price=exit_price,
                        liquidation_price=getattr(pos, "liquidation_price", None),
                        gross_pnl=gross_pnl,
                        fees=fee,
                        net_pnl=net_pnl,
                        exit_reason=reason,
                        entry_ts=pos.updated_at,
                        exit_ts=now_utc,
                    )
                    session.add(trade)

                    # Record Audit Log
                    session.add(
                        AuditLog(
                            actor="position_manager",
                            action="position_closed",
                            payload={
                                "position_id": position_id,
                                "symbol": symbol,
                                "side": side,
                                "qty": quantity,
                                "entry_price": pos.avg_entry_price,
                                "exit_price": exit_price,
                                "gross_pnl": gross_pnl,
                                "fee": fee,
                                "net_pnl": net_pnl,
                                "reason": reason,
                            },
                            status="SUCCESS",
                        )
                    )

                return True, "Executed successfully", exit_price

            except Exception as exc:
                msg = str(exc)
                is_retriable = (
                    "connection" in msg.lower()
                    or "timeout" in msg.lower()
                    or "locked" in msg.lower()
                    or "deadlock" in msg.lower()
                    or "429" in msg
                    or "rate limit" in msg.lower()
                    or "500" in msg
                    or "502" in msg
                    or "503" in msg
                    or "504" in msg
                    or "server error" in msg.lower()
                )
                if is_retriable and attempt < max_retries - 1:
                    wait_time = (attempt + 1) * 2
                    log.warning(
                        "⚠️ Transient broker/DB error for %s (%s). Retrying in %ds (Attempt %d/%d)...",
                        symbol,
                        msg,
                        wait_time,
                        attempt + 1,
                        max_retries,
                    )
                    try:
                        self.alerter.send_alert(
                            title=f"⚠️ Exit Order Retry: {symbol}",
                            description=f"Attempt {attempt + 1}/{max_retries} encountered transient error ({msg}). Retrying in {wait_time}s.",
                            color=COLOR_AMBER,
                        )
                    except Exception:
                        pass
                    # Query broker-side idempotency before retry after timeout/5xx
                    if hasattr(self.broker, "check_exit_order_idempotency"):
                        try:
                            idemp_res = self.broker.check_exit_order_idempotency(position_id, symbol)
                            if idemp_res and idemp_res.get("accepted"):
                                log.info("Broker confirmed exit order already accepted for %s. Skipping duplicate.", symbol)
                                with get_db_session() as session:
                                    p = session.get(Position, position_id)
                                    if p:
                                        p.is_open = False
                                        p.updated_at = datetime.now(timezone.utc)
                                return True, "Broker exit order already accepted", float(idemp_res.get("fill_price", exit_price))
                        except Exception as idemp_exc:
                            log.debug("Broker idempotency check exception: %s", idemp_exc)

                    time.sleep(wait_time)
                    continue
                break

        # Final failure: log critical alert for next monitoring cycle retry
        log.error("🚨 CRITICAL: Exit order for %s FAILED after %d attempts! Error: %s. Will retry on next scan loop.", symbol, max_retries, msg)
        try:
            self.alerter.send_alert(
                title=f"🚨 CRITICAL: Exit Order Failed — {symbol}",
                description=f"Exit order for position #{position_id} ({symbol}) failed after {max_retries} attempts: {msg}.\nPosition remains open and will be retried on next monitor cycle.",
                color=0xE74C3C,
            )
        except Exception:
            pass

        return False, msg, 0.0

    # ─────────────────────────────────────────────────────────────────────────
    # Price and Candle Data Fetching
    # ─────────────────────────────────────────────────────────────────────────
    def get_market_data(
        self, symbol: str, fallback_price: float
    ) -> Tuple[float, float, float, float | None, bool]:
        """
        Fetch latest market price, candle high/low, source_ts, and stale flag.
        Returns: (live_price, high_price, low_price, source_ts, is_stale)
        """
        max_age = getattr(settings, "ACTIVE_QUOTE_MAX_AGE_SEC", 60)
        now_ts = time.time()

        # 1. Try Redis cached 5m candles
        try:
            cached_json = self.r.get(f"candles:5m:{symbol}")
            if cached_json:
                candles = json.loads(cached_json)
                if candles:
                    last_c = candles[-1]
                    close_p = float(last_c.get("close", fallback_price))
                    high_p = float(last_c.get("high", close_p))
                    low_p = float(last_c.get("low", close_p))
                    raw_ts = last_c.get("ts")
                    src_ts = None
                    if raw_ts:
                        if isinstance(raw_ts, (int, float)):
                            src_ts = float(raw_ts)
                        elif isinstance(raw_ts, str):
                            try:
                                src_ts = datetime.fromisoformat(raw_ts).timestamp()
                            except Exception:
                                pass
                    is_stale = (src_ts is None) or ((now_ts - src_ts) > max_age)
                    return close_p, high_p, low_p, src_ts, is_stale
        except Exception:
            pass

        # 2. Try Database recent candle (Candle links to Instrument by FK, not symbol directly)
        try:
            with get_db_session() as session:
                stmt = (
                    select(Candle)
                    .join(Instrument, Candle.instrument_id == Instrument.id)
                    .where(Instrument.symbol == symbol)
                    .order_by(Candle.ts.desc())
                    .limit(1)
                )
                last_db_c = session.scalars(stmt).first()
                if last_db_c:
                    close_p = float(last_db_c.close)
                    high_p = float(last_db_c.high)
                    low_p = float(last_db_c.low)
                    src_ts = last_db_c.ts.timestamp() if last_db_c.ts else None
                    is_stale = (src_ts is None) or ((now_ts - src_ts) > max_age)
                    return close_p, high_p, low_p, src_ts, is_stale
        except Exception:
            pass

        return fallback_price, fallback_price, fallback_price, None, True

    # ─────────────────────────────────────────────────────────────────────────
    # Main 30-Second Position Scan Loop
    # ─────────────────────────────────────────────────────────────────────────
    def scan_open_positions(self) -> None:
        """Scan open positions every 30 seconds for SL, TP, Trailing Stop, and Cutoffs."""
        # Heartbeat: update timestamp in Redis on EVERY scan iteration regardless of branch
        if self.r:
            try:
                self.r.set("macros:heartbeat:exec", str(int(time.time())), ex=300)
                log.debug("Heartbeat written: macros:heartbeat:exec")
            except Exception:
                pass

        now_ist = datetime.now(IST)

        # 1. Market Hours Check for Equities
        market_open = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
        market_close = now_ist.replace(hour=15, minute=30, second=0, microsecond=0)
        is_equity_market_open = (now_ist.weekday() < 5) and (market_open <= now_ist <= market_close)

        # 2. Shutdown Flag
        if os.path.exists(SHUTDOWN_FLAG):
            log.warning("🛑 shutdown.flag detected — stopping sniper scan.")
            return

        # 3. Retrieve Open Positions from DB
        try:
            with get_db_session() as session:
                stmt = select(Position).where(Position.is_open == True)  # noqa: E712
                positions_db = session.scalars(stmt).all()
                positions = [
                    {
                        "id": p.id,
                        "symbol": p.symbol,
                        "product": p.product,
                        "segment": p.segment,
                        "side": p.side,
                        "qty": p.qty,
                        "leverage": p.leverage,
                        "entry_price": float(p.avg_entry_price),
                        "current_price": float(p.current_price or p.avg_entry_price),
                        "sl_price": float(p.sl_price) if p.sl_price is not None else None,
                        "tp_price": float(p.tp_price) if p.tp_price is not None else None,
                        "liquidation_price": float(p.liquidation_price) if p.liquidation_price is not None else None,
                        "margin_used": float(p.margin_used or 0.0),
                        "opened_at_ist": (p.opened_at if hasattr(p, "opened_at") and p.opened_at else p.updated_at).astimezone(IST).strftime("%d/%m/%Y %H:%M:%S"),
                    }
                    for p in positions_db
                ]
        except Exception as exc:
            log.error("Failed to query open positions from database: %s", exc)
            return

        # Past POSITION_IDLE_CUTOFF_IST flat check (Step 0.h, default 15:00 IST, replaces hardcoded 14:15)
        cutoff_str = getattr(settings, "POSITION_IDLE_CUTOFF_IST", "15:00")
        try:
            ch, cm = [int(x) for x in cutoff_str.split(":")]
            cutoff_time = dt_time(ch, cm)
        except Exception:
            cutoff_time = dt_time(15, 0)
        if now_ist.time() >= cutoff_time and not positions:
            log.info("🕐 Past %s, flat. Idling until next session.", cutoff_str)
            return

        if not positions:
            log.info("🔭 Scanning... No open positions to monitor.")
            return

        log.info("🔭 Scanning %d open positions...", len(positions))

        # 4. Cutoff and Emergency Flags
        # Intraday square-off threshold (reads settings.INTRADAY_SQUAREOFF_IST, default 15:20 IST)
        try:
            sq_h, sq_m = [int(x) for x in getattr(settings, "INTRADAY_SQUAREOFF_IST", "15:20").split(":")]
            sq_time = dt_time(sq_h, sq_m)
        except Exception:
            sq_time = dt_time(15, 20)
        is_eod_panic = now_ist.time() >= sq_time

        manual_panic_flag = os.path.exists(PANIC_FLAG)
        try:
            redis_killswitch_active, ks_reason = self.killswitch.is_frozen()
        except Exception as ks_exc:
            log.warning(
                "Redis unavailable during killswitch check (%s) — continuing SL/TP position monitoring from Postgres",
                ks_exc,
            )
            redis_killswitch_active, ks_reason = False, None
        ks_action = getattr(settings, "KILLSWITCH_ACTION", "MONITOR").upper()
        if redis_killswitch_active and ks_action == "MONITOR":
            # Under MONITOR policy, keep monitoring SL/TP stops without forced liquidation
            manual_panic = manual_panic_flag
        else:
            manual_panic = manual_panic_flag or redis_killswitch_active
        today_date = now_ist.strftime("%d/%m/%Y")

        valid_positions: list[dict[str, Any]] = []

        # 5. Zombie Position Cleanup (MIS positions left open from prior days)
        for pos in positions:
            if os.path.exists(SHUTDOWN_FLAG):
                log.warning("🛑 shutdown.flag detected during scan — exiting.")
                return

            opened_date = pos["opened_at_ist"].split(" ")[0]
            symbol = pos["symbol"]
            product = pos["product"].upper()
            segment = pos["segment"].upper()

            # Clean up stale intraday MIS positions from previous sessions
            if opened_date != today_date and product == "MIS" and segment == "EQUITY":
                log.info("🧹 Found zombie position from a previous day: %s — squaring off.", symbol)
                live_price, _, _, _, _ = self.get_market_data(symbol, pos["entry_price"])
                close_side = "SELL" if pos["side"] == "LONG" else "BUY"

                executed, msg, exit_price = self.execute_with_retry(
                    position_id=pos["id"],
                    symbol=symbol,
                    side=close_side,
                    quantity=pos["qty"],
                    exit_price=live_price,
                    reason="ZOMBIE_CLEANUP",
                    product=product,
                    segment=segment,
                    leverage=pos["leverage"],
                    max_retries=2,
                )
                if executed:
                    log.info("✅ Zombie #%d (%s) squared off at ₹%.2f", pos["id"], symbol, exit_price)
                else:
                    log.warning("⚠️ Failed to square off zombie %s: %s", symbol, msg)
                continue

            valid_positions.append(pos)

        positions = valid_positions
        if not positions:
            return

        if manual_panic:
            log.info("🚨 MANUAL /panic COMMAND DETECTED — INITIATING FORCED SQUARE-OFF OF ALL OPEN POSITIONS...")

        # 6. Evaluate Each Position
        for pos in positions:
            if os.path.exists(SHUTDOWN_FLAG):
                log.warning("🛑 shutdown.flag detected — stopping scan.")
                return

            symbol = pos["symbol"]
            pos_id = pos["id"]
            entry_price = pos["entry_price"]
            side = pos["side"]
            is_long = (side == "LONG")
            product = pos["product"].upper()
            segment = pos["segment"].upper()
            qty = pos["qty"]
            leverage = pos["leverage"]

            # Skip equity outside market hours (Crypto trades 24/7)
            if segment == "EQUITY" and not is_equity_market_open and not manual_panic:
                continue

            sl = pos["sl_price"]
            tp = pos["tp_price"]

            # If no SL/TP defined, dynamically derive them from volatility rather than a flat 1%/2%
            if sl is None or tp is None:
                d_sl, d_tp = derive_dynamic_sl_tp(
                    entry_price=entry_price,
                    side="BUY" if is_long else "SELL",
                    symbol=symbol,
                )
                if sl is None:
                    sl = d_sl
                if tp is None:
                    tp = d_tp

            try:
                live_price, high_price, low_price, source_ts, is_stale = self.get_market_data(
                    symbol, entry_price
                )

                if is_stale:
                    # Step 1: Attempt REST fallback quote
                    rest_price = None
                    if hasattr(self.broker, "get_quote"):
                        try:
                            rest_q = self.broker.get_quote(symbol)
                            if rest_q and isinstance(rest_q, dict):
                                q_ts = rest_q.get("ts", time.time())
                                if time.time() - q_ts <= getattr(settings, "ACTIVE_QUOTE_MAX_AGE_SEC", 60):
                                    rest_price = float(rest_q.get("price", 0.0))
                        except Exception as r_exc:
                            log.debug("REST quote fallback failed for %s: %s", symbol, r_exc)

                    if rest_price and rest_price > 0:
                        live_price = rest_price
                        is_stale = False
                        log.info("✅ REST fallback quote recovered for %s: ₹%.2f", symbol, live_price)
                    else:
                        stale_limit = getattr(settings, "ACTIVE_QUOTE_MAX_AGE_SEC", 60)
                        log.warning(
                            "⚠️ STALE QUOTE for %s: quote age exceeds %ds. REST fallback failed.",
                            symbol,
                            stale_limit,
                        )
                        try:
                            self.r.set(
                                f"macros:freeze:stale_quote:{symbol}",
                                f"Stale quote (age > {stale_limit}s)",
                                ex=300,
                            )
                        except Exception as r_exc:
                            log.debug("Could not set stale quote freeze in Redis: %s", r_exc)

                        self.alerter.send_alert(
                            title="⚠️ Stale Price Quote Detected",
                            description=(
                                f"**{symbol}** quote is stale (age > {stale_limit}s). REST fallback failed.\n"
                                f"Checks suspended or exit-at-market policy evaluated."
                            ),
                            color=COLOR_AMBER,
                        )

                        # Step 2: Configurable exit-at-market policy
                        stale_action = getattr(settings, "STALE_QUOTE_ACTION", "HOLD").upper()
                        if stale_action in ("EXIT_MARKET", "EXIT_AT_MARKET"):
                            log.error("🚨 STALE_QUOTE_ACTION=EXIT_MARKET triggered for %s. Executing emergency market exit.", symbol)
                            close_side = "SELL" if is_long else "BUY"
                            self.execute_with_retry(
                                position_id=pos_id,
                                symbol=symbol,
                                side=close_side,
                                quantity=qty,
                                exit_price=entry_price,
                                reason="EMERGENCY_STALE_QUOTE_EXIT",
                                product=product,
                                segment=segment,
                                leverage=leverage,
                            )
                        continue

                # Update live current price and unrealized PnL in database
                unrealized = (live_price - entry_price) * qty if is_long else (entry_price - live_price) * qty
                with get_db_session() as session:
                    p_db = session.get(Position, pos_id)
                    if p_db:
                        p_db.current_price = live_price
                        p_db.unrealized_pnl = round(unrealized, 2)
                        p_db.updated_at = datetime.now(timezone.utc)

                qty_str = f"({qty} units)" if segment == "CRYPTO" else (f"({qty} shares)" if qty > 0 else "")
                log.info(
                    "  → %s %s: Live ₹%s | TP: ₹%s | SL: ₹%s | High: ₹%s | Low: ₹%s",
                    symbol,
                    qty_str,
                    f"{live_price:,.2f}",
                    f"{tp:,.2f}",
                    f"{sl:,.2f}",
                    f"{high_price:,.2f}",
                    f"{low_price:,.2f}",
                )

                # ── Dynamic Trailing Stop Loss ──────────────────────────────
                # Preserves AI target TP without shrinking it!
                trail_updated = False
                should_force_close = manual_panic or (is_eod_panic and product == "MIS" and segment == "EQUITY")

                if not should_force_close:
                    tier = self.sl_tiering.get(symbol, self.sl_tiering["DEFAULT"])
                    sl_mult = tier.get("SL_MULT", 1.0)

                    if is_long:
                        trigger_price = entry_price * (1.0 + 0.004 * sl_mult)
                        if live_price >= trigger_price:
                            trail_amount = live_price * 0.004 * sl_mult
                            potential_new_sl = round(live_price - trail_amount, 2)
                            if potential_new_sl > sl:
                                sl = potential_new_sl
                                with get_db_session() as session:
                                    p_db = session.get(Position, pos_id)
                                    if p_db:
                                        p_db.sl_price = sl
                                trail_updated = True
                                log.info("🛡️ %s Trailing Stop Adjusted! New SL: ₹%.2f (TP preserved at ₹%.2f)", symbol, sl, tp)
                                self.alerter.send_alert(
                                    title="🛡️ Trailing Stop Adjusted!",
                                    description=(
                                        f"**{symbol}** cleared trailing trigger ₹{trigger_price:,.2f}.\n"
                                        f"Stop Loss trailed to **₹{sl:,.2f}**.\n"
                                        f"Take Profit preserved at **₹{tp:,.2f}**."
                                    ),
                                    color=COLOR_AMBER,
                                )
                    else:  # SHORT
                        trigger_price = entry_price * (1.0 - 0.004 * sl_mult)
                        if live_price <= trigger_price:
                            trail_amount = live_price * 0.004 * sl_mult
                            potential_new_sl = round(live_price + trail_amount, 2)
                            if potential_new_sl < sl:
                                sl = potential_new_sl
                                with get_db_session() as session:
                                    p_db = session.get(Position, pos_id)
                                    if p_db:
                                        p_db.sl_price = sl
                                trail_updated = True
                                log.info("🛡️ %s Trailing Stop Adjusted! New SL: ₹%.2f (TP preserved at ₹%.2f)", symbol, sl, tp)
                                self.alerter.send_alert(
                                    title="🛡️ Trailing Stop Adjusted!",
                                    description=(
                                        f"**{symbol}** cleared trailing trigger ₹{trigger_price:,.2f}.\n"
                                        f"Stop Loss trailed to **₹{sl:,.2f}**.\n"
                                        f"Take Profit preserved at **₹{tp:,.2f}**."
                                    ),
                                    color=COLOR_AMBER,
                                )

                if trail_updated:
                    log.info("[Sniper] 🛡️ %s: trail updated this scan — deferring hit-check to next cycle.", symbol)
                    continue

                # ── Hit Reason Determination ─────────────────────────────────
                hit_reason: str | None = None
                fill_price = live_price

                if manual_panic:
                    hit_reason = "🚨 MANUAL PANIC SQUARE-OFF"
                elif is_eod_panic and product == "MIS" and segment == "EQUITY":
                    hit_reason = "⏰ AUTO-SQUARE-OFF"
                elif is_long and (low_price <= sl or live_price <= sl):
                    hit_reason = "🛑 STOP LOSS HIT"
                    fill_price = sl
                elif is_long and (high_price >= tp or live_price >= tp):
                    hit_reason = "🎯 TAKE PROFIT HIT"
                    fill_price = tp
                elif not is_long and (high_price >= sl or live_price >= sl):
                    hit_reason = "🛑 STOP LOSS HIT"
                    fill_price = sl
                elif not is_long and (low_price <= tp or live_price <= tp):
                    hit_reason = "🎯 TAKE PROFIT HIT"
                    fill_price = tp

                # Check CRYPTO Liquidation
                liq_price = pos.get("liquidation_price")
                if not hit_reason and segment == "CRYPTO" and liq_price is not None and leverage > 1.0:
                    liq_info = LiquidationInfo(
                        side=side,
                        entry_price=entry_price,
                        leverage=leverage,
                        liquidation_price=liq_price,
                        margin_used=pos.get("margin_used", 0.0),
                        mmr=MAINTENANCE_MARGIN_RATE,
                    )
                    if is_liquidated(liq_info, current_high=high_price, current_low=low_price):
                        hit_reason = "⚡ LIQUIDATION HIT"
                        fill_price = liq_price

                if not hit_reason:
                    continue

                close_action = "SELL" if is_long else "BUY"
                log.info("⚡ %s FOR %s! EXECUTING %s at ₹%.2f!", hit_reason, symbol, close_action, fill_price)

                # Execute Exit Order
                executed, close_msg, final_price = self.execute_with_retry(
                    position_id=pos_id,
                    symbol=symbol,
                    side=close_action,
                    quantity=qty,
                    exit_price=fill_price,
                    reason=hit_reason,
                    product=product,
                    segment=segment,
                    leverage=leverage,
                    max_retries=3 if should_force_close else 2,
                )

                if not executed:
                    log.warning("⚠️ Execution failed for %s: %s", symbol, close_msg)
                    continue

                # Calculate Net PnL for Alert
                turnover = final_price * qty
                fee = calculate_single_leg_fee(turnover, close_action, product=product, segment=segment)
                if is_long:
                    gross = (final_price - entry_price) * qty
                else:
                    gross = (entry_price - final_price) * qty
                net_pnl = gross - fee

                pnl_str = f"+₹{net_pnl:.2f}" if net_pnl > 0 else (f"-₹{abs(net_pnl):.2f}" if net_pnl < 0 else "₹0.00")
                log.info("🧹 Trade #%d (%s) closed: %s | Net PnL: %s", pos_id, symbol, hit_reason, pnl_str)

                # Dispatch Discord Embed Alert
                asset_label = "Crypto" if segment == "CRYPTO" else "Stock"
                unit_label = "units" if segment == "CRYPTO" else "shares"
                embed_color = COLOR_GREEN if net_pnl > 0 else (COLOR_RED if net_pnl < 0 else COLOR_AMBER)
                self.alerter.send_alert(
                    title=hit_reason,
                    description=(
                        f"**{asset_label}:** {symbol} ({qty} {unit_label})\n"
                        f"**Entry:** ₹{entry_price:,.2f}\n"
                        f"**Exit:** ₹{final_price:,.2f}\n"
                        f"**Net PnL:** **{pnl_str}**"
                    ),
                    color=embed_color,
                    fields=[
                        {"name": "Product", "value": product, "inline": True},
                        {"name": "Segment", "value": segment, "inline": True},
                        {"name": "Leverage", "value": f"{leverage:.1f}x", "inline": True},
                    ],
                )

            except Exception as exc:
                log.error("❌ Error monitoring position %s: %s", symbol, exc, exc_info=True)

        # Clear panic flag if present
        if manual_panic_flag and os.path.exists(PANIC_FLAG):
            try:
                os.remove(PANIC_FLAG)
                log.info("🚨 Manual panic pass complete — panic.flag cleared.")
            except Exception as exc:
                log.warning("Could not remove panic.flag: %s", exc)

    def reconcile_positions_with_broker(self) -> Tuple[bool, str | None]:
        """
        Startup reconciliation for live mode.
        Queries open positions from PostgreSQL and compares against broker.get_positions().
        If any mismatch, sets Redis freeze key and sends critical alert.
        """
        with get_db_session() as session:
            db_positions = {
                p.symbol: p.qty for p in session.query(Position).filter(Position.is_open == True).all()
            }
        broker_positions = {}
        if hasattr(self.broker, "get_positions"):
            try:
                raw_b_pos = self.broker.get_positions()
                for bp in raw_b_pos:
                    sym = bp.get("symbol")
                    qty = abs(int(bp.get("quantity", 0)))
                    if qty > 0:
                        broker_positions[sym] = qty
            except Exception as exc:
                reason = f"Failed to fetch broker positions during reconciliation: {exc}"
                self._freeze_and_alert_reconciliation(reason)
                return False, reason

        mismatches = []
        all_symbols = set(db_positions.keys()) | set(broker_positions.keys())
        for sym in all_symbols:
            db_q = db_positions.get(sym, 0)
            br_q = broker_positions.get(sym, 0)
            if db_q != br_q:
                mismatches.append(f"{sym}: DB={db_q} vs Broker={br_q}")

        if mismatches:
            reason = f"Position mismatch detected: {'; '.join(mismatches)}"
            self._freeze_and_alert_reconciliation(reason)
            return False, reason

        return True, None

    def _freeze_and_alert_reconciliation(self, reason: str) -> None:
        """Lock trading and dispatch Discord alert upon reconciliation failure."""
        if self.r:
            try:
                self.r.set("macros:freeze:reconciliation_mismatch", reason, ex=86400)
            except Exception:
                pass
        try:
            self.alerter.send_alert(
                title="🚨 CRITICAL: Broker Position Reconciliation Mismatch",
                description=f"Startup reconciliation failed:\n{reason}\nTrading entries locked.",
                color=0xE74C3C,
            )
        except Exception:
            pass


def run_sniper_loop() -> None:
    """Standalone CLI / script loop executing every 30 seconds."""
    log.info("🔫 Macros Position Manager (Sniper) Started...")
    log.info("Monitoring open trades every 30 seconds.\n")

    pm = PositionManager()

    # Try importing schedule if available
    has_schedule = False
    try:
        import schedule
        has_schedule = True
    except ImportError:
        has_schedule = False

    if has_schedule:
        import schedule
        pm.scan_open_positions()
        schedule.every().minute.at(":00").do(pm.scan_open_positions)
        schedule.every().minute.at(":30").do(pm.scan_open_positions)
        while True:
            if os.path.exists(SHUTDOWN_FLAG):
                log.warning("🛑 shutdown.flag detected — exiting main loop.")
                break
            schedule.run_pending()
            time.sleep(0.5)
    else:
        # High-accuracy fallback 30s timer loop
        while True:
            if os.path.exists(SHUTDOWN_FLAG):
                log.warning("🛑 shutdown.flag detected — exiting main loop.")
                break
            try:
                pm.scan_open_positions()
            except Exception as exc:
                log.error("Unhandled error in scan_open_positions: %s", exc)
            time.sleep(30)


if __name__ == "__main__":
    run_sniper_loop()
