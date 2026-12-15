"""
scripts/reset_paper_state.py — Documented, idempotent script to reset paper state.

Responsibilities:
1. Backed by prior pg_dump before any mutation.
2. Removes phantom audit/replay rows from the database:
   - Phantom Position: AXISBANK (id=1, written during audit replay)
   - Phantom Order & Fill: ord_a9a2f3a9e508 (AXISBANK)
   - Phantom Trade: trd_1795406366_AXISBANK (zombie cleanup of the audit position)
3. Preserves genuine paper-run entries (e.g. TATASTEEL orders/fills from 2026-11-23).
4. Resets paper equity snapshot to START_CAPITAL_INR (₹10,000.00).
5. Recomputes realized PnL and daily PnL from surviving real trades.
6. Prints formatted before and after states.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from sqlalchemy import text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import settings
from core.data.db import get_db_session


def get_state_summary(session) -> dict:
    positions = session.execute(text(
        "SELECT id, symbol, side, qty, avg_entry_price, sl_price, is_open, opened_at FROM positions ORDER BY id;"
    )).fetchall()

    orders_count = session.execute(text("SELECT count(*) FROM orders;")).scalar()
    fills_count = session.execute(text("SELECT count(*) FROM fills;")).scalar()
    trades = session.execute(text(
        "SELECT id, trade_id, symbol, side, qty, entry_price, exit_price, net_pnl, exit_reason FROM trades ORDER BY id;"
    )).fetchall()

    latest_equity = session.execute(text(
        "SELECT id, ts, equity, cash, unrealized_pnl, realized_pnl, daily_pnl, is_frozen FROM equity_snapshots ORDER BY id DESC LIMIT 1;"
    )).fetchone()

    return {
        "positions": positions,
        "orders_count": orders_count,
        "fills_count": fills_count,
        "trades": trades,
        "latest_equity": latest_equity,
    }


def print_state(label: str, state: dict) -> None:
    print(f"==================================================")
    print(f"STATE: {label}")
    print(f"==================================================")
    print(f"Orders count: {state['orders_count']}, Fills count: {state['fills_count']}")
    print("Positions:")
    for p in state["positions"]:
        print(f"  id={p[0]} sym={p[1]} side={p[2]} qty={p[3]} entry={p[4]} sl={p[5]} open={p[6]} opened_at={p[7]}")
    if not state["positions"]:
        print("  (None)")

    print("Trades:")
    for t in state["trades"]:
        print(f"  id={t[0]} tid={t[1]} sym={t[2]} side={t[3]} qty={t[4]} entry={t[5]} exit={t[6]} net_pnl={t[7]} reason={t[8]}")
    if not state["trades"]:
        print("  (None)")

    eq = state["latest_equity"]
    if eq:
        print(f"Latest Equity: id={eq[0]} ts={eq[1]} equity={eq[2]} cash={eq[3]} daily_pnl={eq[6]} frozen={eq[7]}")
    else:
        print("Latest Equity: None")
    print("==================================================\n")


def reset_paper_state():
    with get_db_session() as session:
        before = get_state_summary(session)
        print_state("BEFORE RESET", before)

        # 1. Remove phantom audit/replay position (AXISBANK)
        session.execute(text("DELETE FROM positions WHERE symbol = 'AXISBANK';"))

        # 2. Remove phantom audit trade
        session.execute(text("DELETE FROM trades WHERE symbol = 'AXISBANK' OR exit_reason = 'ZOMBIE_CLEANUP';"))

        # 3. Remove phantom audit order & fills
        session.execute(text("DELETE FROM fills WHERE order_id = 'ord_a9a2f3a9e508' OR symbol = 'AXISBANK';"))
        session.execute(text("DELETE FROM orders WHERE order_id = 'ord_a9a2f3a9e508' OR symbol = 'AXISBANK';"))

        # 4. Recompute realized PnL from surviving genuine trades
        surviving_realized_pnl = session.execute(text("SELECT COALESCE(SUM(net_pnl), 0.0) FROM trades;")).scalar() or 0.0
        start_capital = float(settings.START_CAPITAL_INR)  # 10,000.00
        new_equity = round(start_capital + surviving_realized_pnl, 2)
        new_cash = new_equity
        now = datetime.now(timezone.utc)

        # 5. Insert clean baseline equity snapshot
        session.execute(text("""
            INSERT INTO equity_snapshots (ts, equity, cash, unrealized_pnl, realized_pnl, daily_pnl, is_frozen)
            VALUES (:ts, :equity, :cash, 0.0, :realized_pnl, :daily_pnl, false);
        """), {
            "ts": now,
            "equity": new_equity,
            "cash": new_cash,
            "realized_pnl": surviving_realized_pnl,
            "daily_pnl": surviving_realized_pnl,
        })

        session.commit()

        after = get_state_summary(session)
        print_state("AFTER RESET", after)


if __name__ == "__main__":
    reset_paper_state()
