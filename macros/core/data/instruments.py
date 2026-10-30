"""
core/data/instruments.py — Upstox Instrument Master resolution.

Resolves trading symbols (e.g. HAL, SAIL, INFY) to official Upstox V2 instrument keys
(e.g. NSE_EQ|INE066F01020, NSE_EQ|INE114A01011).
"""

from __future__ import annotations

import gzip
import json
import logging
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
CACHE_FILE = Path(__file__).resolve().parent.parent.parent / "data" / "upstox_nse_eq.json"

# Known fallback map for test/offline environments
HARDCODED_ISIN_FALLBACK: dict[str, str] = {
    "HAL": "NSE_EQ|INE066F01020",
    "SAIL": "NSE_EQ|INE114A01011",
    "INFY": "NSE_EQ|INE009A01021",
    "TCS": "NSE_EQ|INE467B01029",
    "RELIANCE": "NSE_EQ|INE002A01018",
    "HDFCBANK": "NSE_EQ|INE040A01034",
    "IREDA": "NSE_EQ|INE202E01016",
    "IRFC": "NSE_EQ|INE053F01010",
    "ITC": "NSE_EQ|INE154A01025",
    "LT": "NSE_EQ|INE018A01030",
    "SUNPHARMA": "NSE_EQ|INE044A01036",
    "HINDUNILVR": "NSE_EQ|INE030A01027",
    "IDEA": "NSE_EQ|INE669E01016",
    "ZOMATO": "NSE_EQ|INE758T01015",
    "OLAELEC": "NSE_EQ|INE00YI01010",
}

_MAPPING_CACHE: dict[str, str] | None = None


def load_instrument_master(force_refresh: bool = False) -> dict[str, str]:
    """
    Load the symbol -> instrument_key mapping.
    Tries: in-memory cache -> local JSON file -> remote assets.upstox.com -> hardcoded fallbacks.
    """
    global _MAPPING_CACHE
    if _MAPPING_CACHE is not None and not force_refresh:
        return _MAPPING_CACHE

    mapping: dict[str, str] = {}

    # 1. Try local cache file
    if CACHE_FILE.exists() and not force_refresh:
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                mapping = json.load(f)
                if mapping:
                    _MAPPING_CACHE = mapping
                    return _MAPPING_CACHE
        except Exception as exc:
            logger.warning("Could not read local instrument cache %s: %s", CACHE_FILE, exc)

    # 2. Try remote download if needed
    try:
        logger.info("Downloading daily instrument master from %s", INSTRUMENTS_URL)
        resp = httpx.get(INSTRUMENTS_URL, timeout=15.0)
        if resp.status_code == 200:
            data = json.loads(gzip.decompress(resp.content))
            for item in data:
                if (
                    item.get("segment") == "NSE_EQ"
                    and item.get("trading_symbol")
                    and item.get("instrument_key")
                ):
                    mapping[str(item["trading_symbol"]).upper()] = str(item["instrument_key"])
            if mapping:
                CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with open(CACHE_FILE, "w", encoding="utf-8") as f:
                        json.dump(mapping, f)
                except Exception as w_exc:
                    logger.debug("Failed writing instrument cache file: %s", w_exc)
                _MAPPING_CACHE = mapping
                return _MAPPING_CACHE
    except Exception as exc:
        logger.debug("Remote instrument master download failed (offline or sandboxed): %s", exc)

    # 3. Fallback to hardcoded mapping
    mapping = {**HARDCODED_ISIN_FALLBACK, **mapping}
    _MAPPING_CACHE = mapping
    return _MAPPING_CACHE


def resolve_instrument_key(symbol: str) -> str:
    """
    Resolve a trading symbol (e.g. 'HAL', 'SAIL') to an Upstox instrument key.
    Raises KeyError if symbol cannot be resolved.
    """
    sym = symbol.strip().upper()
    if sym.startswith("NSE_EQ|"):
        return sym

    master = load_instrument_master()
    if sym in master:
        return master[sym]

    if sym in HARDCODED_ISIN_FALLBACK:
        return HARDCODED_ISIN_FALLBACK[sym]

    raise KeyError(f"Upstox instrument key could not be resolved for symbol '{symbol}'")

