"""
core/research — Multi-source research, SSRF-safe fetcher, LLM router, and Devil's Advocate.
"""

from core.research.calendar import MacroCalendar, MacroEvent
from core.research.devils_advocate import DevilsAdvocateAgent, ResearchContext
from core.research.enricher import EnrichedProposal, ProposalEnricher
from core.research.fetcher import SafeFetcher, SSRFSecurityViolation
from core.research.kronos_client import KronosClient
from core.research.llm_router import LLMProvider, LLMResearchOutput, LLMRouter

__all__ = [
    "SSRFSecurityViolation",
    "SafeFetcher",
    "MacroCalendar",
    "MacroEvent",
    "LLMRouter",
    "LLMResearchOutput",
    "LLMProvider",
    "DevilsAdvocateAgent",
    "ResearchContext",
    "ProposalEnricher",
    "EnrichedProposal",
    "KronosClient",
]
