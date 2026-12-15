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
        stale_threshold_bars:     number of missed bars before a symbol is
                                  considered stale (default 2 — see Phase doc)
        interval_seconds:         candle interval in seconds (default 300 = 5m)
    """

    def __init__(
        self,
        top_n: int | None = None,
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

        # Sort by score descending; full equity list when top_n is None, otherwise top_n
        shortlist.sort(key=lambda s: s.score, reverse=True)
        if self.top_n is not None:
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


class FeeViabilityResult(tuple):
    """3-tuple subclass (viable, required_sl_pct, max_allowed_sl_pct) with attached size_result."""
    viable: bool
    required_sl_pct: float
    max_allowed_sl_pct: float
    size_result: Any

    def __new__(cls, viable: bool, required_sl_pct: float, max_allowed_sl_pct: float, size_result: Any):
        inst = super().__new__(cls, (viable, required_sl_pct, max_allowed_sl_pct))
        inst.viable = viable
        inst.required_sl_pct = required_sl_pct
        inst.max_allowed_sl_pct = max_allowed_sl_pct
        inst.size_result = size_result
        return inst


def check_fee_viability(
    price: float,
    atr: float,
    equity: float = 10000.0,
    max_cost_r: float = 0.25,
    fee_viability_k: float = 1.0,  # Unused in formula; kept for config/signature compatibility
    product: str = "equity_intraday",
    max_risk_pct: float = 2.0,
    max_leverage: float = 5.0,
    lot_size: int = 1,
    atr_sl_mult: float = 1.5,
    slippage_pct: float = 0.0,
) -> FeeViabilityResult:
    """
    Phase C3 (Remodeled): Fee-viability pre-screen gate.

    Evaluated at the RISK-CAPPED notional using the shared size_position() function:
      stop% -> qty = floor(max_risk_inr / (stop% * price)) limited by leverage
      -> fees from exec/fees.py at that qty notional -> fee_R = fees / actual_risk_inr
      -> viable iff fee_R <= max_cost_r AND qty >= 1.

    Returns:
      FeeViabilityResult(viable, required_sl_pct, max_allowed_sl_pct, size_result)
      Unpacks as 3-tuple (viable, required_sl_pct, max_allowed_sl_pct) for backwards compatibility.
    """
    from core.strategies.sizing import size_position, SizeResult
    from exec.fees import is_crypto_fee_configured

    if product in ("crypto", "equity_crypto") and not is_crypto_fee_configured():
        dummy_res = SizeResult(
            stop_pct=0.004, qty=0, notional=0.0, actual_risk_inr=0.0,
            fees=0.0, fee_R=float("inf"), branch="low_vol"
        )
        return FeeViabilityResult(False, 1.0, 0.0, dummy_res)

    size_res = size_position(
        price=price,
        atr=atr,
        equity=equity,
        product=product,
        max_risk_pct=max_risk_pct,
        max_leverage=max_leverage,
        lot_size=lot_size,
        atr_sl_mult=atr_sl_mult,
        slippage_pct=slippage_pct,
    )

    is_viable = (size_res.qty >= 1) and (size_res.fee_R <= max_cost_r)

    # Fee % at intended notional
    fee_pct = (size_res.fees / size_res.notional) if size_res.notional > 0 else 1.0
    required_sl_pct = fee_pct / max_cost_r
    max_allowed_sl_pct = size_res.stop_pct

    return FeeViabilityResult(is_viable, required_sl_pct, max_allowed_sl_pct, size_res)
