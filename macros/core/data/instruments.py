"""
core/data/instruments.py — Upstox Instrument Master resolution.

Resolves trading symbols (e.g. HAL, SAIL, INFY) to official Upstox V2 instrument keys
(e.g. NSE_EQ|INE066F01020, NSE_EQ|INE114A01011).
"""

from __future__ import annotations

import gzip
import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
import zoneinfo

import httpx

try:
    from login.upstox_login import get_redis_client
except ImportError:
    def get_redis_client():  # type: ignore
        return None

logger = logging.getLogger(__name__)

IST = zoneinfo.ZoneInfo("Asia/Kolkata")

INSTRUMENTS_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "data"
CACHE_FILE = CACHE_DIR / "upstox_nse_eq.json"

def get_daily_cache_key(d: date) -> str:
    """Return the daily Redis cache key for NSE EQ instrument master."""
    return f"macros:cache:instruments:NSE_EQ:{d.isoformat()}"

# Known fallback map for test/offline environments.
# Used when the remote Upstox instrument master download fails or doesn't
# contain a symbol (e.g., first-boot race, network error in container).
# ISINs verified against NSE as of 2026-11. Keep in sync with
# DEFAULT_ACTIVE_INSTRUMENTS in core/engine.py.
HARDCODED_ISIN_FALLBACK: dict[str, str] = {
    # --- Original universe ---
    "RELIANCE":   "NSE_EQ|INE002A01018",
    "TCS":        "NSE_EQ|INE467B01029",
    "INFY":       "NSE_EQ|INE009A01021",
    "HDFCBANK":   "NSE_EQ|INE040A01034",
    "TATAMOTORS": "NSE_EQ|INE155A01022",  # Tata Motors Ltd
    "ICICIBANK":  "NSE_EQ|INE090A01021",
    # --- Energy / Utilities ---
    "IOCL":       "NSE_EQ|INE242A01010",
    "ONGC":       "NSE_EQ|INE213A01029",
    "BPCL":       "NSE_EQ|INE029A01011",
    "GAIL":       "NSE_EQ|INE129A01019",
    "NTPC":       "NSE_EQ|INE733E01010",
    "POWERGRID":  "NSE_EQ|INE752E01010",
    "TATAPOWER":  "NSE_EQ|INE245A01021",
    "COALINDIA":  "NSE_EQ|INE522F01014",
    "NHPC":       "NSE_EQ|INE848E01016",
    "SUZLON":     "NSE_EQ|INE040H01021",
    "JPPOWER":    "NSE_EQ|INE351F01018",
    "RPOWER":     "NSE_EQ|INE614G01033",
    # --- Metals & Mining ---
    "TATASTEEL":  "NSE_EQ|INE081A01012",
    "SAIL":       "NSE_EQ|INE114A01011",
    "NATIONALUM": "NSE_EQ|INE139A01034",
    "HINDALCO":   "NSE_EQ|INE038A01020",
    "JSWSTEEL":   "NSE_EQ|INE019A01038",
    "VEDL":       "NSE_EQ|INE205A01025",
    # --- Banking & Finance ---
    "SBIN":       "NSE_EQ|INE062A01020",
    "AXISBANK":   "NSE_EQ|INE238A01034",
    "KOTAKBANK":  "NSE_EQ|INE237A01028",
    "BAJFINANCE": "NSE_EQ|INE296A01024",
    "PNB":        "NSE_EQ|INE160A01022",
    "BANKBARODA": "NSE_EQ|INE028A01039",
    "CANBK":      "NSE_EQ|INE476A01014",
    "IOB":        "NSE_EQ|INE565A01014",
    "YESBANK":    "NSE_EQ|INE528G01035",
    "IREDA":      "NSE_EQ|INE202E01016",
    "IRFC":       "NSE_EQ|INE053F01010",
    # --- Technology ---
    "WIPRO":      "NSE_EQ|INE075A01022",
    "HCLTECH":    "NSE_EQ|INE860A01027",
    "TECHM":      "NSE_EQ|INE669C01036",
    # --- Auto ---
    "MARUTI":     "NSE_EQ|INE585B01010",
    "M&M":        "NSE_EQ|INE101A01026",
    "OLAELEC":    "NSE_EQ|INE00YI01010",
    # --- FMCG / Consumer ---
    "ITC":        "NSE_EQ|INE154A01025",
    "HINDUNILVR": "NSE_EQ|INE030A01027",
    "TRIDENT":    "NSE_EQ|INE064C01022",
    # --- Pharma ---
    "SUNPHARMA":  "NSE_EQ|INE044A01036",
    # --- Telecom ---
    "BHARTIARTL": "NSE_EQ|INE397D01024",
    "IDEA":       "NSE_EQ|INE669E01016",
    # --- Infra / Capital Goods / Defence ---
    "LT":         "NSE_EQ|INE018A01030",
    "ADANIPORTS": "NSE_EQ|INE742F01042",
    "GMRINFRA":   "NSE_EQ|INE776C01039",
    "IRB":        "NSE_EQ|INE821I01022",
    "BEL":        "NSE_EQ|INE263A01024",
    "HAL":        "NSE_EQ|INE066F01020",
    # --- Realty ---
    "DLF":        "NSE_EQ|INE271C01023",
    # --- Additional previously in fallback ---
    "ZOMATO":     "NSE_EQ|INE758T01015",
}

_MAPPING_CACHE: dict[str, str] | None = None
_MAPPING_CACHE_DATE: date | None = None
_TICK_CACHE: dict[str, float] | None = None
_TICK_CACHE_DATE: date | None = None


def _normalize_tick_rupees(raw_tick: Any, default: float = 0.05) -> float:
    """Convert Upstox NSE.json.gz tick_size (paise, e.g. 1.0, 5.0, 50.0, 100.0) to rupees."""
    try:
        val = float(raw_tick)
    except (TypeError, ValueError):
        return default
    if val <= 0:
        return default
    return round(val / 100.0, 4) if val >= 1.0 else round(val, 4)


def round_to_tick(price: float, tick_size: float = 0.05) -> float:
    """Round a LIMIT price to the nearest valid NSE tick_size in rupees."""
    tick = tick_size if tick_size and tick_size > 0 else 0.05
    return round(round(price / tick) * tick, 4)


def load_instrument_master(
    force_refresh: bool = False,
    target_date: date | None = None,
    redis_client: Any = None,
) -> dict[str, str]:
    """
    Load the symbol -> instrument_key mapping.
    Caches per IST day:
      1. In-memory cache for today's IST date
      2. Redis key macros:cache:instruments:NSE_EQ:YYYY-MM-DD (TTL 24h)
      3. Local daily file data/upstox_nse_eq_YYYY-MM-DD.json
      4. Remote assets.upstox.com download
      5. Hardcoded fallbacks
    """
    global _MAPPING_CACHE, _MAPPING_CACHE_DATE, _TICK_CACHE, _TICK_CACHE_DATE
    today_ist = target_date or datetime.now(timezone.utc).astimezone(IST).date()
    cache_key = get_daily_cache_key(today_ist)
    tick_cache_key = f"macros:cache:instruments:NSE_EQ_TICKS:{today_ist.isoformat()}"
    daily_cache_file = CACHE_DIR / f"upstox_nse_eq_{today_ist.isoformat()}.json"
    daily_tick_file = CACHE_DIR / f"upstox_nse_eq_ticks_{today_ist.isoformat()}.json"

    if _MAPPING_CACHE is not None and not force_refresh and _MAPPING_CACHE_DATE == today_ist:
        return _MAPPING_CACHE

    mapping: dict[str, str] = {}
    ticks: dict[str, float] = {}

    # 1. Try Redis cache
    try:
        r = redis_client or get_redis_client()
        if r is not None:
            cached_val = r.get(cache_key)
            if cached_val:
                if isinstance(cached_val, bytes):
                    cached_val = cached_val.decode("utf-8")
                mapping = json.loads(cached_val)
                if mapping:
                    _MAPPING_CACHE = mapping
                    _MAPPING_CACHE_DATE = today_ist
                    return _MAPPING_CACHE
    except Exception as r_exc:
        logger.debug("Redis instrument cache lookup error: %s", r_exc)

    # 2. Try daily local cache file
    if daily_cache_file.exists() and not force_refresh:
        try:
            with open(daily_cache_file, "r", encoding="utf-8") as f:
                mapping = json.load(f)
                if mapping:
                    _MAPPING_CACHE = mapping
                    _MAPPING_CACHE_DATE = today_ist
                    try:
                        r = get_redis_client()
                        if r is not None:
                            r.set(cache_key, json.dumps(mapping), ex=86400)
                    except Exception:
                        pass
                    return _MAPPING_CACHE
        except Exception as exc:
            logger.warning("Could not read daily instrument cache %s: %s", daily_cache_file, exc)
    elif CACHE_FILE.exists() and not force_refresh:
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                mapping = json.load(f)
                if mapping:
                    _MAPPING_CACHE = mapping
                    _MAPPING_CACHE_DATE = today_ist
                    return _MAPPING_CACHE
        except Exception as exc:
            logger.warning("Could not read local instrument cache %s: %s", CACHE_FILE, exc)

    # 3. Try remote download if needed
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
                    sym_u = str(item["trading_symbol"]).upper()
                    mapping[sym_u] = str(item["instrument_key"])
                    if item.get("tick_size") is not None:
                        ticks[sym_u] = _normalize_tick_rupees(item["tick_size"])
            if mapping:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                try:
                    with open(daily_cache_file, "w", encoding="utf-8") as f:
                        json.dump(mapping, f)
                    with open(CACHE_FILE, "w", encoding="utf-8") as f:
                        json.dump(mapping, f)
                    if ticks:
                        with open(daily_tick_file, "w", encoding="utf-8") as f:
                            json.dump(ticks, f)
                except Exception as w_exc:
                    logger.debug("Failed writing instrument cache file: %s", w_exc)

                try:
                    r = redis_client or get_redis_client()
                    if r is not None:
                        r.set(cache_key, json.dumps(mapping), ex=86400)
                        if ticks:
                            r.set(tick_cache_key, json.dumps(ticks), ex=86400)
                except Exception as r_exc:
                    logger.debug("Failed saving instrument cache to Redis: %s", r_exc)

                _MAPPING_CACHE = mapping
                _MAPPING_CACHE_DATE = today_ist
                if ticks:
                    _TICK_CACHE = ticks
                    _TICK_CACHE_DATE = today_ist
                return _MAPPING_CACHE
    except Exception as exc:
        logger.debug("Remote instrument master download failed (offline or sandboxed): %s", exc)

    # 4. Fallback to hardcoded mapping
    mapping = {**HARDCODED_ISIN_FALLBACK, **mapping}
    _MAPPING_CACHE = mapping
    _MAPPING_CACHE_DATE = today_ist
    return _MAPPING_CACHE


def get_tick_size(symbol: str, default: float = 0.05, redis_client: Any = None) -> float:
    """Return the NSE EQ tick_size (in rupees) for symbol from the per-day cache."""
    global _TICK_CACHE, _TICK_CACHE_DATE
    sym = symbol.strip().upper()
    today_ist = datetime.now(timezone.utc).astimezone(IST).date()
    if _TICK_CACHE is not None and _TICK_CACHE_DATE == today_ist and sym in _TICK_CACHE:
        return float(_TICK_CACHE[sym])

    # 1. Try Redis tick cache
    try:
        r = redis_client or get_redis_client()
        if r is not None:
            t_val = r.get(f"macros:cache:instruments:NSE_EQ_TICKS:{today_ist.isoformat()}")
            if t_val:
                if isinstance(t_val, bytes):
                    t_val = t_val.decode("utf-8")
                _TICK_CACHE = json.loads(t_val)
                _TICK_CACHE_DATE = today_ist
                if sym in _TICK_CACHE:
                    return float(_TICK_CACHE[sym])
    except Exception:
        pass

    # 2. Try daily tick file or trigger load_instrument_master
    daily_tick_file = CACHE_DIR / f"upstox_nse_eq_ticks_{today_ist.isoformat()}.json"
    if not daily_tick_file.exists():
        load_instrument_master(target_date=today_ist, redis_client=redis_client)
    if _TICK_CACHE and sym in _TICK_CACHE:
        return float(_TICK_CACHE[sym])
    if daily_tick_file.exists():
        try:
            with open(daily_tick_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            _TICK_CACHE = data
            _TICK_CACHE_DATE = today_ist
            if sym in data:
                return float(data[sym])
        except Exception:
            pass
    return default


def resolve_instrument_key(symbol: str, redis_client: Any = None) -> str:
    """
    Resolve a trading symbol (e.g. 'HAL', 'SAIL') to an Upstox instrument key.
    Raises KeyError if symbol cannot be resolved.
    """
    sym = symbol.strip().upper()
    if sym.startswith("NSE_EQ|"):
        return sym

    master = load_instrument_master(redis_client=redis_client)
    if sym in master:
        return master[sym]

    if sym in HARDCODED_ISIN_FALLBACK:
        return HARDCODED_ISIN_FALLBACK[sym]

    raise KeyError(f"Upstox instrument key could not be resolved for symbol '{symbol}'")

