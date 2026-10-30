"""
macros/eval — Paper evaluation orchestrator, reporting, and audit verification.
"""

from eval.audit_verifier import AuditVerificationError, AuditVerifier
from eval.orchestrator import (
    DailyEvaluationStats,
    EvaluationRunResult,
    PaperEvaluationOrchestrator,
)
from eval.reporter import PaperEvaluationReporter

__all__ = [
    "PaperEvaluationOrchestrator",
    "DailyEvaluationStats",
    "EvaluationRunResult",
    "PaperEvaluationReporter",
    "AuditVerifier",
    "AuditVerificationError",
]
