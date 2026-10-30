"""risk_guard package for risk limits, shrink-before-block, kill switch, and order signing."""

from risk_guard.caps import CapBreachError, RiskCapsValidator
from risk_guard.compliance import ComplianceError, ComplianceValidator
from risk_guard.guard import RiskGuard
from risk_guard.killswitch import KILLSWITCH_REDIS_KEY, KillSwitchMonitor
from risk_guard.shrink import shrink_proposal_size
from risk_guard.signer import build_signed_order, get_canonical_payload, sign_order

__all__ = [
    "CapBreachError",
    "ComplianceError",
    "ComplianceValidator",
    "KILLSWITCH_REDIS_KEY",
    "KillSwitchMonitor",
    "RiskCapsValidator",
    "RiskGuard",
    "build_signed_order",
    "get_canonical_payload",
    "shrink_proposal_size",
    "sign_order",
]
