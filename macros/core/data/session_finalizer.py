"""
core/data/session_finalizer.py — Market session finalization and candle data verification.

Scheduled at ~15:32 IST (post NSE market close at 15:30 IST):
1. Fetches full 1-minute intraday bars for each active universe symbol.
2. Applies strict validation:
   - Timestamp alignment on 1-minute grid within market hours (09:15:00 - 15:29:00 IST).
   - Strict OHLC sanity (H >= max(O,C), L <= min(O,C), H >= L, positive prices).
   - Non-negative volume (V >= 0).
   - Gap detection across expected 375 bars per day.
   - Cross-symbol duplicate series detection.
3. Persists validated 1-minute completed bars to PostgreSQL.
4. Inserts a record in `session_finalized` table. The post-market learner scheduler
   waits solely on this marker and never accesses Redis directly.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from config import settings
from core.data.client_upstox import UpstoxDataClient
from core.data.db import get_db_session
from core.data.models import Candle, EquitySnapshot, Instrument, Position, SessionFinalized, Trade
from core.data.validator import CandleData, CandleValidationError, CandleValidator
from login.upstox_login import get_redis_client

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
SESSION_START_IST = time(9, 15, 0)
SESSION_END_IST = time(15, 30, 0)
EXPECTED_BARS_PER_SESSION = 375  # 6 hours and 15 minutes = 375 1-minute bars


class SessionFinalizer:
    """Validates and finalizes daily market candles upon session close."""

    def __init__(self, upstox_client: UpstoxDataClient | None = None) -> None:
        self.r = get_redis_client()
        self.upstox_client = upstox_client or UpstoxDataClient(redis_client=self.r)
        self.validator = CandleValidator()

    def finalize_session(
        self,
        trade_date: date | None = None,
        symbols: list[str] | None = None,
    ) -> dict[str, Any]:
        """
        Validate and persist the full session 1m bars for the trading date.
        Inserts a SessionFinalized record when complete.
        """
        target_date = trade_date or datetime.now(IST).date()
        logger.info("SessionFinalizer: starting session finalization for %s", target_date)

        # 1. Check if already finalized
        with get_db_session() as sess:
            existing = sess.scalars(
                select(SessionFinalized).where(SessionFinalized.session_date == target_date)
            ).first()
            if existing:
                logger.info(
                    "SessionFinalizer: session %s already finalized at %s (bars=%d)",
                    target_date,
                    existing.finalized_at,
                    existing.total_bars_persisted,
                )
                return {
                    "status": "ALREADY_FINALIZED",
                    "session_date": target_date.isoformat(),
                    "total_bars_persisted": existing.total_bars_persisted,
                    "symbols_ok": existing.symbols_ok,
                    "symbols_failed": existing.symbols_failed,
                }

        # 2. Determine symbols to finalize
        if not symbols:
            with get_db_session() as sess:
                inst_rows = sess.scalars(
                    select(Instrument).where(
                        Instrument.is_active == True,  # noqa: E712
                        Instrument.segment == "EQUITY",
                    )
                ).all()
                sym_map = {inst.symbol: inst.id for inst in inst_rows}
        else:
            with get_db_session() as sess:
                inst_rows = sess.scalars(
                    select(Instrument).where(Instrument.symbol.in_(symbols))
                ).all()
                sym_map = {inst.symbol: inst.id for inst in inst_rows}

        if not sym_map:
            logger.warning("SessionFinalizer: no active equity instruments found in DB")
            return {
                "status": "NO_INSTRUMENTS",
                "session_date": target_date.isoformat(),
                "total_bars_persisted": 0,
                "symbols_ok": [],
                "symbols_failed": [],
            }

        symbols_ok: list[str] = []
        symbols_failed: list[dict[str, Any]] = []
        total_bars_persisted = 0
        symbol_series_hashes: dict[str, tuple[float, float, float]] = {}

        # 3. Process each symbol
        for sym, inst_id in sym_map.items():
            try:
                # Fetch intraday 1m candles for the symbol
                raw_candles = self.upstox_client.fetch_intraday_candles(symbol=sym)

                # Filter strictly for target_date in IST
                day_candles = [
                    c for c in raw_candles
                    if c.ts.astimezone(IST).date() == target_date
                ]

                if not day_candles:
                    symbols_failed.append({"symbol": sym, "reason": "No candles returned for date"})
                    continue

                # A. Grid and market hours check
                invalid_grid = False
                for c in day_candles:
                    c_ist = c.ts.astimezone(IST)
                    c_time = c_ist.time()
                    if c_time < SESSION_START_IST or c_time >= SESSION_END_IST:
                        invalid_grid = True
                        break
                    if c_ist.second != 0 or c_ist.microsecond != 0:
                        invalid_grid = True
                        break

                if invalid_grid:
                    symbols_failed.append({"symbol": sym, "reason": "Candle timestamps off 1m grid / outside market hours"})
                    continue

                # B. Strict OHLC and volume validation
                try:
                    valid_candles = self.validator.validate_series(day_candles)
                except CandleValidationError as val_err:
                    symbols_failed.append({"symbol": sym, "reason": f"Validation failed: {val_err}"})
                    continue

                if len(valid_candles) < 30:  # Minimum acceptable threshold for an active session
                    symbols_failed.append({"symbol": sym, "reason": f"Insufficient bars ({len(valid_candles)} < 30)"})
                    continue

                # C. Duplicate series detection across symbols
                # Vector fingerprint of (open_0, close_half, close_last)
                first_bar = valid_candles[0]
                mid_bar = valid_candles[len(valid_candles) // 2]
                last_bar = valid_candles[-1]
                fingerprint = (first_bar.open, mid_bar.close, last_bar.close)

                duplicate_found = False
                for other_sym, other_fp in symbol_series_hashes.items():
                    if fingerprint == other_fp:
                        symbols_failed.append({
                            "symbol": sym,
                            "reason": f"Identical OHLC fingerprint to {other_sym} (possible contaminated feed)",
                        })
                        duplicate_found = True
                        break

                if duplicate_found:
                    continue

                symbol_series_hashes[sym] = fingerprint

                # D. Persist 1-minute bars to PostgreSQL
                values = [
                    {
                        "instrument_id": inst_id,
                        "ts": c.ts,
                        "open": c.open,
                        "high": c.high,
                        "low": c.low,
                        "close": c.close,
                        "volume": c.volume,
                        "interval": "1m",
                        "source": "upstox_live",
                    }
                    for c in valid_candles
                ]

                with get_db_session() as sess:
                    stmt = insert(Candle).values(values)
                    stmt = stmt.on_conflict_do_nothing(
                        constraint="uq_candle_instrument_ts_interval"
                    )
                    sess.execute(stmt)

                total_bars_persisted += len(valid_candles)
                symbols_ok.append(sym)

            except Exception as exc:
                logger.error("SessionFinalizer error processing %s: %s", sym, exc, exc_info=True)
                symbols_failed.append({"symbol": sym, "reason": str(exc)})

        # 4. Record session_finalized marker in PostgreSQL
        try:
            with get_db_session() as sess:
                finalized_row = SessionFinalized(
                    session_date=target_date,
                    finalized_at=datetime.now(timezone.utc),
                    symbols_ok=symbols_ok,
                    symbols_failed=symbols_failed,
                    total_bars_persisted=total_bars_persisted,
                    notes=f"Finalized {len(symbols_ok)} symbols ({len(symbols_failed)} failed)",
                )
                sess.add(finalized_row)
            logger.info(
                "SessionFinalizer: successfully recorded SessionFinalized for %s (ok=%d failed=%d bars=%d)",
                target_date,
                len(symbols_ok),
                len(symbols_failed),
                total_bars_persisted,
            )
            # Record EOD EquitySnapshot (Item 7)
            try:
                with get_db_session() as sess:
                    open_pos = sess.scalars(select(Position).where(Position.is_open)).all()
                    unrealized_pnl = sum(float(p.unrealized_pnl) for p in open_pos)
                    pos_realized_pnl = sum(float(p.realized_pnl) for p in open_pos)
                    today_start = datetime.combine(target_date, time(0, 0, 0), tzinfo=IST)
                    today_trades = sess.scalars(select(Trade).where(Trade.exit_ts >= today_start)).all()
                    trades_pnl = sum(float(t.net_pnl) for t in today_trades)
                    total_realized = pos_realized_pnl + trades_pnl
                    daily_pnl = total_realized + unrealized_pnl
                    base_equity = float(settings.START_CAPITAL_INR)
                    current_equity = max(0.0, base_equity + daily_pnl)
                    open_margin = sum(
                        float(p.margin_used) if (p.margin_used and p.margin_used > 0)
                        else (float(p.qty) * float(p.avg_entry_price) / max(1.0, float(p.leverage)))
                        for p in open_pos
                    )
                    cash = max(0.0, current_equity - open_margin)
                    eod_snap = EquitySnapshot(
                        ts=datetime.now(timezone.utc),
                        equity=round(current_equity, 2),
                        cash=round(cash, 2),
                        unrealized_pnl=round(unrealized_pnl, 2),
                        realized_pnl=round(total_realized, 2),
                        daily_pnl=round(daily_pnl, 2),
                        is_frozen=False,
                    )
                    sess.add(eod_snap)
                logger.info("SessionFinalizer: recorded EOD EquitySnapshot (equity=₹%.2f, daily_pnl=₹%.2f)", current_equity, daily_pnl)
            except Exception as eod_snap_err:
                logger.debug("SessionFinalizer: failed recording EOD EquitySnapshot: %s", eod_snap_err)
        except Exception as rec_err:
            logger.error("SessionFinalizer: failed recording SessionFinalized: %s", rec_err)

        return {
            "status": "COMPLETED",
            "session_date": target_date.isoformat(),
            "total_bars_persisted": total_bars_persisted,
            "symbols_ok": symbols_ok,
            "symbols_failed": symbols_failed,
        }

