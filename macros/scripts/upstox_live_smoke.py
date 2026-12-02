"""
scripts/upstox_live_smoke.py — Read-only live smoke check for UpstoxClient (Tier U11).

Never places, modifies, or cancels any order; never prints tokens.
"""
from __future__ import annotations

import logging
import sys

from core.data.upstox_client import UpstoxClient

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("upstox_smoke")


def main() -> int:
    client = UpstoxClient(timeout=5.0, max_attempts=2)
    tok = client.get_access_token()
    if not tok or tok.startswith("paper_"):
        logger.error("No live access token found in Redis.")
        return 1

    funds = client.get_funds_and_margin_v3(token=tok)
    pos = client.get_short_term_positions(token=tok)
    ob = client.get_order_book(token=tok)
    trades = client.get_trades_for_day(token=tok)

    logger.info(
        "LIVE_SMOKE_OK: funds_status=%s positions=%d orders=%d trades=%d",
        funds.status, len(pos.data), len(ob.data), len(trades.data),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
