"""
core/strategies/allocator.py — Proposal allocator.

Receives up to PROPOSALS_PER_CYCLE (5) proposals from the runner and selects
SELECTED_PER_CYCLE (2) that pass all filters.

Filter chain (applied in order):
  1. edge_below_cost  — expected gross edge < fee total → reject
  2. sector_budget    — sector risk budget already exhausted → reject
  3. Rank by confidence → take top SELECTED_PER_CYCLE

Fee estimation uses the same Upstox intraday fee model as PaperBroker
(exec/fees.py) to ensure parity.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from core.strategies.proposal import AllocationResult, Proposal, RejectedProposal
from core.strategies.sizing import check_sector_budget

try:
    from config import settings
except ImportError:
    try:
        from macros.config import settings  # type: ignore[no-reuse-def]
    except ImportError:
        settings = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


@dataclass
class AllocatorConfig:
    proposals_per_cycle: int = 5
    selected_per_cycle: int = 2
    equity: float = 1000.0
    sector_risk_budget_pct: float = 3.0
    min_confidence: float = 0.0    # optional minimum confidence gate


class ProposalAllocator:
    """
    Selects the best proposals from a cycle's candidates.

    Args:
        config:            AllocatorConfig with limits.
        fee_calculator:    Callable(entry_value, exit_value) → total_fee_inr.
                           Defaults to Upstox intraday fee approximation.
        open_sector_risk:  Current open position risk by sector {sector: risk_inr}.
    """

    def __init__(
        self,
        config: AllocatorConfig | None = None,
        fee_calculator: Callable[[float, float], float] | None = None,
        open_sector_risk: dict[str, float] | None = None,
    ) -> None:
        self.config = config or AllocatorConfig()
        self._fee_fn = fee_calculator or _default_fee_estimate
        self._open_sector_risk = open_sector_risk or {}

    def allocate(self, proposals: list[Proposal]) -> AllocationResult:
        """
        Filter and rank proposals, returning the top SELECTED_PER_CYCLE.

        Args:
            proposals: list of Proposal objects from the strategy runner.

        Returns:
            AllocationResult with selected and rejected proposals.
        """
        cycle_id = proposals[0].cycle_id if proposals else uuid.uuid4().hex
        selected: list[Proposal] = []
        rejected: list[RejectedProposal] = []

        # Sort by confidence descending before filtering
        candidates = sorted(proposals, key=lambda p: p.confidence, reverse=True)

        sector_risk_snapshot = dict(self._open_sector_risk)  # mutable copy

        for proposal in candidates:
            if len(selected) >= self.config.selected_per_cycle:
                rejected.append(RejectedProposal(proposal=proposal, reason="quota_filled"))
                continue

            # ── Filter 0: Data source integrity ──────────────────────────────
            _env = getattr(settings, "MACROS_ENV", "dev") if settings is not None else "dev"
            if _env != "dev" and getattr(proposal, "source", "upstox_live") == "synthetic":
                logger.warning(
                    "Rejecting proposal %s: synthetic data source is forbidden in %s mode",
                    proposal.proposal_id,
                    _env,
                )
                rejected.append(RejectedProposal(proposal=proposal, reason="synthetic_data_forbidden"))
                continue

            # ── Filter 1: edge_below_cost ─────────────────────────────────────
            entry_value = proposal.entry_price * proposal.requested_qty
            tp_value = proposal.tp * proposal.requested_qty
            total_fee = self._fee_fn(entry_value, tp_value)
            gross_edge = proposal.expected_edge_inr()

            if gross_edge <= total_fee:
                logger.debug(
                    "edge_below_cost: %s gross_edge=%.2f fee=%.2f",
                    proposal.symbol, gross_edge, total_fee,
                )
                rejected.append(RejectedProposal(proposal=proposal, reason="edge_below_cost"))
                continue

            # ── Filter 2: sector budget ────────────────────────────────────────
            budget_ok, current_risk, max_allowed = check_sector_budget(
                sector=proposal.sector,
                new_proposal_risk_inr=proposal.risk_inr(),
                open_positions_by_sector=sector_risk_snapshot,
                equity=self.config.equity,
                sector_risk_budget_pct=self.config.sector_risk_budget_pct,
            )
            if not budget_ok:
                logger.debug(
                    "sector_budget_exceeded: %s sector=%s current=%.2f max=%.2f",
                    proposal.symbol, proposal.sector, current_risk, max_allowed,
                )
                rejected.append(RejectedProposal(proposal=proposal, reason="sector_budget_exceeded"))
                continue

            # ── Filter 3: minimum confidence ──────────────────────────────────
            if proposal.confidence < self.config.min_confidence:
                rejected.append(RejectedProposal(proposal=proposal, reason="low_confidence"))
                continue

            # ── Accepted ──────────────────────────────────────────────────────
            selected.append(proposal)
            # Update running sector risk so subsequent proposals in same sector
            # see the accumulated budget usage
            sector_risk_snapshot[proposal.sector] = (
                sector_risk_snapshot.get(proposal.sector, 0.0) + proposal.risk_inr()
            )

        logger.info(
            "Allocator: cycle=%s proposals=%d selected=%d rejected=%d",
            cycle_id, len(proposals), len(selected), len(rejected),
        )
        return AllocationResult(
            cycle_id=cycle_id,
            ts=datetime.now(UTC).isoformat(),
            selected=selected,
            rejected=rejected,
        )

    def persist_decisions(self, result: AllocationResult) -> None:
        """Write allocator decisions to Postgres decisions table."""
        from sqlalchemy import text

        from core.data.db import get_db_session

        with get_db_session() as session:
            for p in result.selected:
                session.execute(text("""
                    INSERT INTO decisions
                        (proposal_id, symbol, strategy, verdict, requested_qty,
                         approved_qty, shrink_applied, reason, ts)
                    VALUES
                        (:pid, :sym, :strat, 'ALLOCATOR_APPROVED', :qty,
                         :qty, false, 'allocated', now())
                """), {
                    "pid": p.proposal_id, "sym": p.symbol,
                    "strat": p.strategy, "qty": p.requested_qty,
                })
            for r in result.rejected:
                session.execute(text("""
                    INSERT INTO decisions
                        (proposal_id, symbol, strategy, verdict, requested_qty,
                         approved_qty, shrink_applied, reason, ts)
                    VALUES
                        (:pid, :sym, :strat, 'ALLOCATOR_REJECTED', :qty,
                         0, false, :reason, now())
                """), {
                    "pid": r.proposal.proposal_id, "sym": r.proposal.symbol,
                    "strat": r.proposal.strategy, "qty": r.proposal.requested_qty,
                    "reason": r.reason,
                })

    def allocate_enriched(
        self,
        enriched_proposals: list,  # list[EnrichedProposal]
    ) -> AllocationResult:
        """
        Filter and rank EnrichedProposal candidates, ranking by adjusted_confidence
        and filtering out any proposal caught in a macro blackout window.
        """
        cycle_id = (
            enriched_proposals[0].proposal.cycle_id
            if enriched_proposals
            else uuid.uuid4().hex
        )
        selected: list[Proposal] = []
        rejected: list[RejectedProposal] = []

        # Sort by adjusted_confidence descending
        candidates = sorted(
            enriched_proposals,
            key=lambda ep: ep.adjusted_confidence,
            reverse=True,
        )

        sector_risk_snapshot = dict(self._open_sector_risk)

        for ep in candidates:
            proposal = ep.proposal
            if len(selected) >= self.config.selected_per_cycle:
                rejected.append(RejectedProposal(proposal=proposal, reason="quota_filled"))
                continue

            # ── Filter 0: Macro Blackout Window ──────────────────────────────
            if ep.in_no_trade_window:
                reason = ep.no_trade_reason or "macro_blackout_window"
                logger.debug("macro_blackout: %s reason=%s", proposal.symbol, reason)
                rejected.append(RejectedProposal(proposal=proposal, reason=reason))
                continue

            # ── Filter 1: edge_below_cost ─────────────────────────────────────
            entry_value = proposal.entry_price * proposal.requested_qty
            tp_value = proposal.tp * proposal.requested_qty
            total_fee = self._fee_fn(entry_value, tp_value)
            gross_edge = proposal.expected_edge_inr()

            if gross_edge <= total_fee:
                logger.debug(
                    "edge_below_cost: %s gross_edge=%.2f fee=%.2f",
                    proposal.symbol, gross_edge, total_fee,
                )
                rejected.append(RejectedProposal(proposal=proposal, reason="edge_below_cost"))
                continue

            # ── Filter 2: sector budget ────────────────────────────────────────
            budget_ok, current_risk, max_allowed = check_sector_budget(
                sector=proposal.sector,
                new_proposal_risk_inr=proposal.risk_inr(),
                open_positions_by_sector=sector_risk_snapshot,
                equity=self.config.equity,
                sector_risk_budget_pct=self.config.sector_risk_budget_pct,
            )
            if not budget_ok:
                logger.debug(
                    "sector_budget_exceeded: %s sector=%s current=%.2f max=%.2f",
                    proposal.symbol, proposal.sector, current_risk, max_allowed,
                )
                rejected.append(RejectedProposal(proposal=proposal, reason="sector_budget_exceeded"))
                continue

            # ── Filter 3: minimum confidence (evaluated on adjusted_confidence)
            if ep.adjusted_confidence < self.config.min_confidence:
                rejected.append(RejectedProposal(proposal=proposal, reason="low_confidence"))
                continue

            # ── Accepted ──────────────────────────────────────────────────────
            selected.append(proposal)
            sector_risk_snapshot[proposal.sector] = (
                sector_risk_snapshot.get(proposal.sector, 0.0) + proposal.risk_inr()
            )

        logger.info(
            "Allocator (Enriched): cycle=%s candidates=%d selected=%d rejected=%d",
            cycle_id, len(enriched_proposals), len(selected), len(rejected),
        )
        return AllocationResult(
            cycle_id=cycle_id,
            ts=datetime.now(UTC).isoformat(),
            selected=selected,
            rejected=rejected,
        )

    def persist_enrichments(self, enrichments: list) -> None:  # list[EnrichedProposal]
        """Write research enrichments to proposal_enrichments table."""
        import json

        from sqlalchemy import text

        from core.data.db import get_db_session

        with get_db_session() as session:
            for ep in enrichments:
                # Build Kronos signal JSON blob (None when Kronos was disabled/unavailable)
                kronos_signal_json: str | None = None
                if getattr(ep, "kronos_direction", None) is not None:
                    kronos_signal_json = json.dumps({
                        "direction": ep.kronos_direction,
                        "confidence": ep.kronos_confidence,
                        "delta": ep.kronos_delta,
                    })

                session.execute(text("""
                    INSERT INTO proposal_enrichments
                        (proposal_id, cycle_id, symbol, sentiment_score,
                         base_confidence, adjusted_confidence, sources, objections,
                         key_themes, source_conflict, in_no_trade_window,
                         no_trade_reason, llm_provider, kronos_signal, ts)
                    VALUES
                        (:pid, :cid, :sym, :sent, :base_conf, :adj_conf,
                         :sources, :objections, :themes, :conflict,
                         :no_trade, :no_trade_reason, :provider, :kronos_signal, now())
                    ON CONFLICT (proposal_id) DO UPDATE SET
                        sentiment_score = EXCLUDED.sentiment_score,
                        adjusted_confidence = EXCLUDED.adjusted_confidence,
                        objections = EXCLUDED.objections,
                        llm_provider = EXCLUDED.llm_provider,
                        kronos_signal = EXCLUDED.kronos_signal
                """), {
                    "pid": ep.proposal.proposal_id,
                    "cid": ep.proposal.cycle_id,
                    "sym": ep.proposal.symbol,
                    "sent": float(ep.sentiment_score),
                    "base_conf": float(ep.proposal.confidence),
                    "adj_conf": float(ep.adjusted_confidence),
                    "sources": json.dumps(ep.sources),
                    "objections": json.dumps(ep.objections),
                    "themes": json.dumps(ep.key_themes),
                    "conflict": bool(ep.source_conflict),
                    "no_trade": bool(ep.in_no_trade_window),
                    "no_trade_reason": ep.no_trade_reason,
                    "provider": ep.llm_provider,
                    "kronos_signal": kronos_signal_json,
                })



# ── Default fee estimator (Upstox intraday approximation) ────────────────────

def _default_fee_estimate(entry_value: float, exit_value: float) -> float:
    """
    Approximate Upstox intraday fee for a round trip.
    Mirrors exec/fees.py UpstoxFeeModel.calculate_intraday_fees().

    Full fee breakdown:
      Brokerage:    min(20, 0.001 × value) per leg
      STT:          0.025% on sell leg
      Exchange:     0.00345% on both legs
      SEBI:         10 per crore (1e7) on both legs
      GST:          18% on (brokerage + exchange + SEBI)
      Stamp:        0.003% on buy leg
    """
    def _leg_fee(value: float, is_buy: bool) -> float:
        brokerage = min(20.0, 0.001 * value)
        stt = 0.00025 * value if not is_buy else 0.0
        exchange = 0.0000345 * value
        sebi = 10.0 / 1e7 * value
        gst = 0.18 * (brokerage + exchange + sebi)
        stamp = 0.00003 * value if is_buy else 0.0
        return brokerage + stt + exchange + sebi + gst + stamp

    return _leg_fee(entry_value, is_buy=True) + _leg_fee(exit_value, is_buy=False)
