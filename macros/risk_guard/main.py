"""
risk_guard/main.py — Isolated Risk Guard HTTP Service.

Security boundary (STRIDE T-03):
- Only risk-guard holds RISK_SIGNING_KEY.
- Evaluates strategy proposals against kill switch, compliance, and risk caps.
- Signs valid orders with HMAC-SHA256.
- macros-core calls this service via HTTP over private internal bridge network.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from typing import Any

import uvicorn
from fastapi import FastAPI
from pydantic import BaseModel

from config import log_startup_config, settings, validate_required_startup_env
from risk_guard.guard import RiskGuard
from utils.logging_filter import configure_logging_redaction

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging_redaction(service_name="risk-guard")
    validate_required_startup_env()
    logger.info("risk-guard starting")
    logger.info("config: %s", log_startup_config())
    _ = settings.RISK_SIGNING_KEY.get_secret_value()
    logger.info("signing key loaded (value redacted)")
    logger.info("risk-guard service initialized on port 8000")
    get_guard()
    yield


app = FastAPI(title="Macros Risk Guard", docs_url=None, redoc_url=None, lifespan=lifespan)
_guard: RiskGuard | None = None


def get_guard() -> RiskGuard:
    global _guard
    if _guard is None:
        _guard = RiskGuard()
    return _guard


class ProposalRequest(BaseModel):
    proposal: dict[str, Any]
    current_equity: float
    current_daily_pnl: float
    current_open_positions: int
    available_cash: float
    open_positions_notional: float = 0.0
    open_positions_used_margin: float = 0.0





@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy"}


@app.post("/evaluate_proposal")
def evaluate_proposal_endpoint(req: ProposalRequest) -> dict[str, Any]:
    guard = get_guard()
    decision, signed_order = guard.process_proposal(
        proposal=req.proposal,
        current_equity=req.current_equity,
        current_daily_pnl=req.current_daily_pnl,
        current_open_positions=req.current_open_positions,
        available_cash=req.available_cash,
        open_positions_notional=req.open_positions_notional,
        open_positions_used_margin=req.open_positions_used_margin,
    )
    return {
        "verdict": getattr(decision, "verdict", "REJECTED"),
        "approved_qty": getattr(decision, "approved_qty", 0),
        "reason": getattr(decision, "reason", None),
        "signed_order": signed_order,
    }


@app.post("/verify_order")
def verify_order_endpoint(order: dict[str, Any]) -> dict[str, Any]:
    """
    Verify order HMAC signature using the isolated signing key.
    Uses risk_guard.signer directly — exec module is not available in this container.
    """
    key_str = settings.RISK_SIGNING_KEY.get_secret_value()
    import hmac as _hmac
    from risk_guard.signer import sign_order

    signature = order.get("signature")
    order_id = str(order.get("order_id", "unknown"))
    if not signature:
        logger.warning("verify_order: order %s has no signature", order_id)
        return {"valid": False, "error": "missing_signature"}
    try:
        expected = sign_order(order, key_hex=key_str)
        valid = _hmac.compare_digest(str(signature), expected)
        if not valid:
            logger.warning("verify_order: signature mismatch for order %s", order_id)
        return {"valid": valid}
    except Exception as exc:
        logger.error("verify_order: error verifying order %s: %s", order_id, exc)
        return {"valid": False, "error": str(exc)}


def main() -> None:
    configure_logging_redaction(service_name="risk-guard")
    uvicorn.run(app, host="0.0.0.0", port=8000, log_config=None)  # noqa: S104


if __name__ == "__main__":
    main()
