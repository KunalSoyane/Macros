"""
core/research/enricher.py — Proposal enrichment engine with confidence bounding and invariants.

Implements Phase 5 Definition of Done & Security Gate 1:
  - Enriches each Proposal with sentiment score, sources, devil's advocate objections,
    source conflict flag, and macro blackout check.
  - Security Gate 1 Invariant:
    * entry_price, sl, tp, requested_qty, side, and symbol are completely immutable.
    * LLM sentiment can only adjust confidence by at most ±LLM_SCORE_INFLUENCE_CAP (0.20).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from config import settings
from core.research.calendar import MacroCalendar
from core.research.devils_advocate import DevilsAdvocateAgent, ResearchContext
from core.research.fetcher import NewsItem, SafeFetcher
from core.strategies.proposal import Proposal

logger = logging.getLogger(__name__)


@dataclass
class EnrichedProposal:
    """A Proposal enriched with research context, sentiment, and devil's advocate critique."""

    proposal: Proposal
    sentiment_score: float
    sources: list[str]
    objections: list[str]
    key_themes: list[str]
    source_conflict: bool
    in_no_trade_window: bool
    no_trade_reason: str | None
    llm_provider: str
    adjusted_confidence: float
    ts: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal_id": self.proposal.proposal_id,
            "cycle_id": self.proposal.cycle_id,
            "symbol": self.proposal.symbol,
            "strategy": self.proposal.strategy,
            "side": self.proposal.side,
            "entry_price": self.proposal.entry_price,
            "sl": self.proposal.sl,
            "tp": self.proposal.tp,
            "requested_qty": self.proposal.requested_qty,
            "base_confidence": self.proposal.confidence,
            "adjusted_confidence": self.adjusted_confidence,
            "sentiment_score": self.sentiment_score,
            "sources": self.sources,
            "objections": self.objections,
            "key_themes": self.key_themes,
            "source_conflict": self.source_conflict,
            "in_no_trade_window": self.in_no_trade_window,
            "no_trade_reason": self.no_trade_reason,
            "llm_provider": self.llm_provider,
            "ts": self.ts,
        }


def compute_adjusted_confidence(
    base_confidence: float,
    sentiment_score: float,
    side: str,
    cap: float | None = None,
) -> float:
    """
    Adjust confidence based on sentiment and trade direction, strictly clamped
    by LLM_SCORE_INFLUENCE_CAP.

    For BUY:
      positive sentiment (+1.0) increases confidence by up to +cap
      negative sentiment (-1.0) decreases confidence by up to -cap
    For SELL:
      negative sentiment (-1.0) supports the trade, increasing confidence by up to +cap
      positive sentiment (+1.0) decreases confidence by up to -cap

    Max permitted shift: |adj - base| <= cap.
    Output is clamped to [0.0, 1.0].
    """
    influence_cap = cap if cap is not None else settings.LLM_SCORE_INFLUENCE_CAP

    # Directional multiplier (+1 for BUY alignment, -1 for SELL alignment)
    direction = 1.0 if side.upper() == "BUY" else -1.0
    effective_sentiment = sentiment_score * direction

    # Bound multiplier to [-influence_cap, +influence_cap]
    delta = effective_sentiment * influence_cap

    # Strict bounds check: delta can never exceed influence_cap
    delta = max(-influence_cap, min(influence_cap, delta))

    adjusted = base_confidence + delta
    return round(max(0.0, min(1.0, adjusted)), 4)


class ProposalEnricher:
    """
    Coordinates research fetchers, macro calendar, and Devil's Advocate agent to enrich proposals.
    """

    def __init__(
        self,
        agent: DevilsAdvocateAgent | None = None,
        calendar: MacroCalendar | None = None,
        fetcher: SafeFetcher | None = None,
    ) -> None:
        self.agent = agent or DevilsAdvocateAgent()
        self.calendar = calendar or MacroCalendar()
        self.fetcher = fetcher or SafeFetcher()

    def enrich(
        self,
        proposal: Proposal,
        news_items: Sequence[NewsItem] | None = None,
        check_time: datetime | None = None,
    ) -> EnrichedProposal:
        """
        Enrich a single proposal.
        Guarantees that proposal trade parameters (price, SL, TP, qty) remain untouched.
        """
        # Snapshot immutable fields to verify invariant
        orig_entry = proposal.entry_price
        orig_sl = proposal.sl
        orig_tp = proposal.tp
        orig_qty = proposal.requested_qty
        orig_side = proposal.side
        orig_symbol = proposal.symbol

        # 1. Macro Calendar Check
        in_blackout, blackout_reason = self.calendar.get_active_blackout(
            proposal.symbol, check_time=check_time
        )

        # 2. News / Context Assembly
        items = list(news_items) if news_items is not None else []
        reason_str = proposal.reasoning.get("reason", "")
        tech_summary = (
            f"Regime: {proposal.regime_label}, Sector: {proposal.sector}, "
            f"BaseConfidence: {proposal.confidence:.2f}, Reasoning: {reason_str}"
        )

        ctx = ResearchContext(
            symbol=proposal.symbol,
            sector=proposal.sector,
            side=proposal.side,
            strategy=proposal.strategy,
            technical_summary=tech_summary,
            news_items=items,
        )

        # 3. Devil's Advocate Critique & LLM Analysis
        output, provider, has_conflict, deduped_news = self.agent.critique(ctx)

        # 4. Bounded Confidence Adjustment (Security Gate 1)
        adj_conf = compute_adjusted_confidence(
            base_confidence=proposal.confidence,
            sentiment_score=output.sentiment_score,
            side=proposal.side,
            cap=settings.LLM_SCORE_INFLUENCE_CAP,
        )

        # 5. Invariant Check (assert nothing modified original proposal trade spec)
        if (
            proposal.entry_price != orig_entry
            or proposal.sl != orig_sl
            or proposal.tp != orig_tp
            or proposal.requested_qty != orig_qty
            or proposal.side != orig_side
            or proposal.symbol != orig_symbol
        ):
            raise RuntimeError(
                "Security Gate 1 Violation: "
                "Proposal trade parameters were modified during enrichment!"
            )

        sources = [item.url or item.title for item in deduped_news]

        return EnrichedProposal(
            proposal=proposal,
            sentiment_score=output.sentiment_score,
            sources=sources,
            objections=output.objections,
            key_themes=output.key_themes,
            source_conflict=has_conflict,
            in_no_trade_window=in_blackout,
            no_trade_reason=blackout_reason,
            llm_provider=provider,
            adjusted_confidence=adj_conf,
        )

    def enrich_batch(
        self,
        proposals: Sequence[Proposal],
        news_map: dict[str, list[NewsItem]] | None = None,
        check_time: datetime | None = None,
    ) -> list[EnrichedProposal]:
        """Enrich a batch of proposals."""
        res: list[EnrichedProposal] = []
        news_dict = news_map or {}
        for p in proposals:
            items = news_dict.get(p.symbol, [])
            res.append(self.enrich(p, news_items=items, check_time=check_time))
        return res
