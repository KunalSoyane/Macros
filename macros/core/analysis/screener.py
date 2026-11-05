"""
core/analysis/screener.py — Symbol screener with staleness and affordability filters.

Security rules enforced here:
  1. Symbol whitelist: every candidate symbol is verified against the
     instruments table before any further processing.  A symbol string that
     does not exist in instruments.symbol is unconditionally rejected.
  2. Stale-data guard: if the most recent candle for a symbol is older than
     ``stale_threshold_bars`` × interval_seconds, the symbol is flagged STALE,
     an alert is emitted, and the symbol is excluded for this cycle.
  3. Affordability filter: symbols whose minimum lot cost (price × lot_size)
     exceeds the account's available buying power (cash × max_leverage) are
     dropped with reason 'unaffordable'.

Output is a ScreenerResult with a ``shortlist`` (accepted symbols) and
``rejected`` (symbols with reasons).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

# Characters that are never valid in an exchange symbol
_SYMBOL_WHITELIST_RE = re.compile(r'^[A-Z0-9\-_]{1,32}$')


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class ScreenedSymbol:
    symbol: str
    sector: str
    price: float
    lot_size: int
    score: float          # relative volume × return momentum composite
    affordable: bool


@dataclass
class RejectedSymbol:
    symbol: str
    reason: str           # 'not_in_instruments' | 'stale_data' | 'unaffordable' | 'invalid_format'


@dataclass
class ScreenerResult:
    ts: str
    chosen_sector: str
    shortlist: list[ScreenedSymbol] = field(default_factory=list)
    rejected: list[RejectedSymbol] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "ts": self.ts,
            "chosen_sector": self.chosen_sector,
            "shortlist": [s.__dict__ for s in self.shortlist],
            "rejected": [r.__dict__ for r in self.rejected],
        }


# ── Screener ──────────────────────────────────────────────────────────────────

class SymbolScreener:
    """
    Screens a candidate list of symbols, returning an affordable shortlist.

    Args:
        top_n:                    max shortlist size (from settings.SCAN_TOP_N)
        stale_threshold_bars:     number of missed bars before a symbol is
                                  considered stale (default 2 — see Phase doc)
        interval_seconds:         candle interval in seconds (default 300 = 5m)
    """

    def __init__(
        self,
        top_n: int = 10,
        stale_threshold_bars: int = 2,
        interval_seconds: int = 300,
    ) -> None:
        self.top_n = top_n
        self.stale_threshold_bars = stale_threshold_bars
        self.interval_seconds = interval_seconds

    def _is_valid_symbol_format(self, symbol: str) -> bool:
        """Reject anything that doesn't look like a clean exchange symbol."""
        return bool(_SYMBOL_WHITELIST_RE.match(symbol))

    def screen(
        self,
        candidates: list[dict],
        instruments_whitelist: dict[str, dict],  # {symbol: {sector, lot_size, tick_size}}
        available_cash: float,
        max_leverage: float,
        chosen_sector: str,
    ) -> ScreenerResult:
        """
        Screen candidates and return shortlist.

        ``candidates`` format:
          [{
            "symbol": str,
            "price": float,
            "last_candle_ts": datetime (UTC),
            "volume": float,
            "avg_volume": float,
            "return_pct": float,
          }]

        ``instruments_whitelist`` must be sourced exclusively from the DB.
        """
        now = datetime.now(timezone.utc)
        buying_power = available_cash * max_leverage
        stale_cutoff_s = self.stale_threshold_bars * self.interval_seconds

        shortlist: list[ScreenedSymbol] = []
        rejected: list[RejectedSymbol] = []

        for c in candidates:
            sym = c.get("symbol", "")

            # ── Security Gate 1: format check ─────────────────────────────
            if not self._is_valid_symbol_format(sym):
                logger.warning("Screener: rejecting invalid symbol format %r", sym)
                rejected.append(RejectedSymbol(symbol=sym, reason="invalid_format"))
                continue

            # ── Security Gate 1b: instrument whitelist check ───────────────
            if sym not in instruments_whitelist:
                logger.warning("Screener: rejecting unknown symbol %r (not in instruments)", sym)
                rejected.append(RejectedSymbol(symbol=sym, reason="not_in_instruments"))
                continue

            # ── Security Gate 2: staleness check ──────────────────────────
            last_ts: datetime | None = c.get("last_candle_ts")
            if last_ts is not None:
                # Ensure timezone-aware
                if last_ts.tzinfo is None:
                    last_ts = last_ts.replace(tzinfo=timezone.utc)
                age_s = (now - last_ts).total_seconds()
                if age_s > stale_cutoff_s:
                    logger.warning(
                        "Screener: stale data for %r (age=%.0fs > threshold=%.0fs)",
                        sym, age_s, stale_cutoff_s,
                    )
                    rejected.append(RejectedSymbol(symbol=sym, reason="stale_data"))
                    continue

            inst = instruments_whitelist[sym]
            price = c.get("price", 0.0)
            lot_size = inst.get("lot_size", 1)
            min_cost = price * lot_size

            # ── Security Gate 3: affordability ────────────────────────────
            if min_cost > buying_power:
                logger.debug(
                    "Screener: %r unaffordable (cost=%.2f > buying_power=%.2f)",
                    sym, min_cost, buying_power,
                )
                rejected.append(RejectedSymbol(symbol=sym, reason="unaffordable"))
                continue

            # ── Score: relative volume × return momentum ──────────────────
            avg_vol = c.get("avg_volume", 0.0)
            vol_ratio = (c.get("volume", 0.0) / avg_vol) if avg_vol > 0 else 1.0
            ret_pct = c.get("return_pct", 0.0)
            # Normalise to a 0-100 score
            score = min(100.0, max(0.0, 50.0 + ret_pct * 10 + (vol_ratio - 1) * 20))

            shortlist.append(
                ScreenedSymbol(
                    symbol=sym,
                    sector=inst.get("sector", ""),
                    price=price,
                    lot_size=lot_size,
                    score=round(score, 2),
                    affordable=True,
                )
            )

        # Sort by score descending, trim to top_n
        shortlist.sort(key=lambda s: s.score, reverse=True)
        shortlist = shortlist[: self.top_n]

        logger.info(
            "Screener: sector=%r shortlist=%d rejected=%d",
            chosen_sector, len(shortlist), len(rejected),
        )
        return ScreenerResult(
            ts=now.isoformat(),
            chosen_sector=chosen_sector,
            shortlist=shortlist,
            rejected=rejected,
        )

    def instruments_whitelist_from_db(self, sector: str | None = None) -> dict[str, dict]:
        """
        Load instrument records from Postgres for the given sector (or all sectors).
        This is the ONLY authoritative source for the whitelist.
        """
        from sqlalchemy import text
        from core.data.db import get_db_session

        if sector:
            sql = text(
                "SELECT symbol, sector, lot_size, tick_size FROM instruments "
                "WHERE is_active = true AND sector = :sector"
            )
            params: dict = {"sector": sector}
        else:
            sql = text(
                "SELECT symbol, sector, lot_size, tick_size FROM instruments WHERE is_active = true"
            )
            params = {}

        with get_db_session() as session:
            rows = session.execute(sql, params).fetchall()

        return {
            row[0]: {"sector": row[1], "lot_size": row[2], "tick_size": row[3]}
            for row in rows
        }


def check_fee_viability(
    price: float,
    atr: float,
    max_cost_r: float = 0.25,
    fee_viability_k: float = 0.75,
    product: str = "equity_intraday",
) -> tuple[bool, float, float]:
    """
    Phase C3: Fee-viability pre-screen.

    Enforces that round-trip transaction costs do not consume more than
    max_cost_r of 1R risk at the natural ATR stop distance.

    Formula:
        fees_per_share = round_trip_fees(price, price, product)
        required_sl_pct = fees_per_share / (max_cost_r * price)
        max_allowed_sl_pct = fee_viability_k * (atr / price)
        viable = required_sl_pct <= max_allowed_sl_pct

    Returns:
        (is_viable, required_sl_pct, max_allowed_sl_pct)
    """
    if price <= 0.0 or atr <= 0.0:
        return False, 0.0, 0.0

    from exec.fees import CryptoFeesUnsetError, calculate_round_trip_fees, is_crypto_fee_configured

    if product in ("crypto", "equity_crypto") and not is_crypto_fee_configured():
        return False, 1.0, 0.0

    try:
        fee_res = calculate_round_trip_fees(price, price, product=product)
    except CryptoFeesUnsetError:
        return False, 1.0, 0.0
    fees_per_share = fee_res.total_fee

    required_sl_pct = fees_per_share / (max_cost_r * price)
    atr_pct = atr / price
    max_allowed_sl_pct = fee_viability_k * atr_pct

    is_viable = required_sl_pct <= max_allowed_sl_pct
    return is_viable, required_sl_pct, max_allowed_sl_pct
