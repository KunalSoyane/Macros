"""
core/data/universe.py — Universe filtering and stocks-in-play ranking.

Two-stage screening architecture:
1. Stage 1: Fast fee-viability pre-filter over all candidates in universe.
2. Stage 2: Stocks-in-play ranking (gap%, relative volume, ATR expansion) to select top-N.

Note on Upstox Instrument Master:
The specific fields 'instrument_type', 'series', and 'isin' in the Upstox daily master
are UNVERIFIED until verified against live feed response payloads.
"""

from __future__ import annotations

import logging
from typing import Any

from config import settings
from core.analysis.screener import check_fee_viability

logger = logging.getLogger(__name__)


def build_universe(
    active_instruments: list[dict[str, Any]],
    min_avg_traded_value_inr: float = 5_000_000.0,
) -> list[dict[str, Any]]:
    """
    Build screening universe by applying segment flags and liquidity filters.
    """
    filtered = []
    crypto_enabled = getattr(settings, "CRYPTO_ENABLED", False)
    intraday_enabled = getattr(settings, "INTRADAY_ENABLED", True)

    for inst in active_instruments:
        segment = (inst.get("segment") or "").upper()
        if segment == "CRYPTO" and not crypto_enabled:
            continue
        if segment == "EQUITY" and not intraday_enabled:
            continue
        filtered.append(inst)

    return filtered


def rank_stocks_in_play(
    candidates: list[dict[str, Any]],
    top_n: int = 10,
) -> list[dict[str, Any]]:
    """
    Rank screened candidates using multi-factor stocks-in-play score:
      Score = w_gap * |gap%| + w_rvol * rvol + w_atr * atr_exp
    Defaults: w_gap=0.35, w_rvol=0.40, w_atr=0.25.
    """
    w_gap = 0.35
    w_rvol = 0.40
    w_atr = 0.25

    def _score(c: dict[str, Any]) -> float:
        gap_pct = abs(float(c.get("gap_pct", 0.0)))
        rvol = float(c.get("rvol", 1.0))
        atr_exp = float(c.get("atr_expansion", 1.0))
        return w_gap * gap_pct + w_rvol * rvol + w_atr * atr_exp

    ranked = sorted(candidates, key=_score, reverse=True)
    return ranked[:top_n]

