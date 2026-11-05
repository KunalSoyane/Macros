"""
core/data/router.py — Data client resolver for multi-exchange market data.
"""

from __future__ import annotations

from typing import Any


def resolve_data_client(
    instrument: dict[str, Any],
    clients_map: dict[str, Any],
) -> Any:
    """
    Resolve the appropriate data client from a pre-built clients map based on instrument metadata.
    Exchange 'COINDCX' or segment 'CRYPTO' routes to CoinDCX client, otherwise Upstox.
    """
    exchange = (instrument.get("exchange") or "").upper()
    segment = (instrument.get("segment") or "").upper()
    sym = (instrument.get("symbol") or "").upper()

    if exchange == "COINDCX" or segment == "CRYPTO" or "USDT" in sym:
        return clients_map["coindcx"]
    return clients_map["upstox"]

