"""
core/strategies/proposal.py — Proposal and AllocationResult data classes.

A Proposal is the atomic output of a strategy agent.
An AllocationResult is the output of the allocator for one cycle.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime


def _proposal_id() -> str:
    return uuid.uuid4().hex


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class Proposal:
    """
    One trade proposal emitted by a strategy agent.

    All monetary values are in INR (or USDT for crypto).
    ``confidence`` is in [0.0, 1.0]; higher means the strategy is more certain.
    ``reasoning`` stores the full indicator snapshot for the audit trail.
    """

    strategy: str           # strategy name (matches strategies.name in DB)
    symbol: str             # e.g. 'INFY', 'BTCUSDT'
    side: str               # 'BUY' | 'SELL'
    entry_price: float      # proposed entry (current close or limit price)
    sl: float               # stop-loss price
    tp: float               # take-profit price
    requested_qty: int      # lots (sized by sizing.py)
    risk_pct: float         # risk as % of equity
    confidence: float       # [0.0, 1.0]
    reasoning: dict         # TechnicalSnapshot fields + strategy-specific inputs
    regime_label: str       # regime at proposal time
    sector: str             # sector of the symbol

    # Self-tuning & product mode metadata
    product: str = "equity_intraday"
    rr: float = 2.0
    cost_r: float = 0.0
    p_star: float = 0.0
    params_version: int | None = None
    source: str = "upstox_live"  # "upstox_live" | "upstox_hist" | "synthetic"

    # Auto-generated fields
    proposal_id: str = field(default_factory=_proposal_id)
    cycle_id: str = ""      # set by runner before persisting
    ts: str = field(default_factory=_utc_now)

    def risk_inr(self) -> float:
        """Monetary risk: qty × |entry - sl|."""
        return self.requested_qty * abs(self.entry_price - self.sl)

    def expected_edge_inr(self) -> float:
        """Gross expected edge (before fees): qty × |tp - entry|."""
        return self.requested_qty * abs(self.tp - self.entry_price)

    def reward_risk_ratio(self) -> float:
        """TP distance / SL distance."""
        sl_dist = abs(self.entry_price - self.sl)
        if sl_dist == 0:
            return 0.0
        return abs(self.tp - self.entry_price) / sl_dist


@dataclass
class RejectedProposal:
    """A proposal that did not pass allocator filters."""
    proposal: Proposal
    reason: str   # 'edge_below_cost' | 'sector_budget_exceeded' | 'low_confidence'


@dataclass
class AllocationResult:
    """
    Output of the allocator for one cycle.

    ``selected`` holds ≤ SELECTED_PER_CYCLE approved proposals.
    ``rejected`` holds all proposals that did not make the cut.
    ``cycle_id`` is shared across all proposals in the cycle.
    """
    cycle_id: str
    ts: str
    selected: list[Proposal] = field(default_factory=list)
    rejected: list[RejectedProposal] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "cycle_id": self.cycle_id,
            "ts": self.ts,
            "selected_count": len(self.selected),
            "rejected_count": len(self.rejected),
            "selected": [
                {
                    "proposal_id": p.proposal_id,
                    "strategy": p.strategy,
                    "symbol": p.symbol,
                    "side": p.side,
                    "entry_price": p.entry_price,
                    "sl": p.sl,
                    "tp": p.tp,
                    "requested_qty": p.requested_qty,
                    "risk_pct": p.risk_pct,
                    "confidence": p.confidence,
                    "sector": p.sector,
                }
                for p in self.selected
            ],
            "rejected": [
                {
                    "proposal_id": r.proposal.proposal_id,
                    "strategy": r.proposal.strategy,
                    "symbol": r.proposal.symbol,
                    "reason": r.reason,
                }
                for r in self.rejected
            ],
        }
