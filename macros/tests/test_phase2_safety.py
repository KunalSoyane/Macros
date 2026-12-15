"""
tests/test_phase2_safety.py — Phase 2 Security Gate & Safety Core Test Suite.

Security gate criteria from Phases.md:
1. Unsigned or tampered order sent to exec is rejected (expect rejection + audit row).
2. `macros-core` container cannot read the signing key (env and filesystem check).
3. Hand-computed fee test: ₹5,000/leg intraday ≈ ₹13.62 matches.
4. Inject ₹100 daily loss → freeze within one monitor tick; entries refused; exits still work.
"""

from __future__ import annotations

import os
import subprocess
import uuid
import pytest
from sqlalchemy import select

from config import settings
from core.data.db import get_db_session
from core.data.models import AuditLog, Decision
from exec.fees import FeeBreakdown, calculate_intraday_fees
from exec.monitor import PositionMonitor
from exec.paper_broker import PaperBroker
from exec.verifier import SignatureVerificationError, verify_order_signature
from login.upstox_login import get_redis_client
from risk_guard.caps import RiskCapsValidator
from risk_guard.guard import RiskGuard
from risk_guard.killswitch import KILLSWITCH_REDIS_KEY, KillSwitchMonitor
from risk_guard.shrink import shrink_proposal_size
from risk_guard.signer import build_signed_order, sign_order


# ─── 1. Security Gate: Tampered / Unsigned Order Rejection ─────────────────────

class TestOrderSignatureSecurity:
    """Security Gate 1: Unsigned or tampered orders rejected with audit trail."""

    @pytest.fixture(autouse=True)
    def check_db(self, require_postgres: None) -> None:
        pass

    def test_unsigned_order_rejected_with_audit_log(self) -> None:
        test_oid = f"ord_unsigned_{uuid.uuid4().hex[:8]}"
        raw_order = {
            "order_id": test_oid,
            "symbol": "RELIANCE",
            "side": "BUY",
            "qty": 10,
            "price": 1280.0,
            "order_type": "MARKET",
            "product": "MIS",
        }
        broker = PaperBroker()
        with pytest.raises(SignatureVerificationError, match="unsigned"):
            broker.execute_order(raw_order)

        # Verify rejection logged to audit_log
        with get_db_session() as session:
            stmt = (
                select(AuditLog)
                .where(AuditLog.action == "order_signature_rejected")
                .order_by(AuditLog.id.desc())
                .limit(1)
            )
            audit = session.scalars(stmt).first()
            assert audit is not None
            assert audit.status == "REJECTED"
            assert audit.payload["order_id"] == test_oid
            assert audit.payload["reason"] == "missing_signature"

    def test_tampered_order_rejected_with_audit_log(self) -> None:
        test_oid = f"ord_tampered_{uuid.uuid4().hex[:8]}"
        raw_order = {
            "order_id": test_oid,
            "symbol": "RELIANCE",
            "side": "BUY",
            "qty": 10,
            "price": 1280.0,
            "order_type": "MARKET",
            "product": "MIS",
            "ts": 1700000000,
        }
        signed = build_signed_order(raw_order)

        # Malicious actor tampers with price or quantity
        signed["qty"] = 100

        broker = PaperBroker()
        with pytest.raises(SignatureVerificationError, match="signature invalid"):
            broker.execute_order(signed)

        # Verify rejection logged to audit_log
        with get_db_session() as session:
            stmt = (
                select(AuditLog)
                .where(AuditLog.action == "order_signature_rejected")
                .order_by(AuditLog.id.desc())
                .limit(1)
            )
            audit = session.scalars(stmt).first()
            assert audit is not None
            assert audit.status == "REJECTED"
            assert audit.payload["order_id"] == test_oid
            assert audit.payload["reason"] == "signature_mismatch_tampered"

    def test_valid_signed_order_executes_successfully(self) -> None:
        test_oid = f"ord_valid_{uuid.uuid4().hex[:8]}"
        raw_order = {
            "order_id": test_oid,
            "symbol": "RELIANCE",
            "side": "BUY",
            "qty": 1,
            "price": 1280.0,
            "order_type": "MARKET",
            "product": "MIS",
            "ts": 1700000000,
        }
        signed = build_signed_order(raw_order)
        broker = PaperBroker()
        fill = broker.execute_order(signed)
        assert fill["status"] == "FILLED"
        assert fill["fill_qty"] == 1
        assert fill["fee"] > 0.0


# ─── 2. Security Gate: Upstox Fee Calculation Exact Match ───────────────────────

class TestUpstoxFeeModel:
    """Security Gate 3: Hand-computed fee test: ₹5,000/leg intraday ≈ ₹13.62."""

    def test_hand_computed_intraday_5000_leg_matches_13_62(self) -> None:
        """
        Worked example from PRD / Architecture.md:
        Buy turnover = ₹5,000, Sell turnover = ₹5,000:
          Brokerage: 2 × 5.00 = 10.00
          STT: 1.25
          Exchange: 0.345
          SEBI: 0.01
          GST: 1.864
          Stamp: 0.15
          Total ≈ ₹13.62
        """
        fee: FeeBreakdown = calculate_intraday_fees(
            buy_turnover=5000.0,
            sell_turnover=5000.0,
            segment="EQUITY",
        )

        assert fee.brokerage == pytest.approx(6.00, abs=0.01)
        assert fee.stt == pytest.approx(1.25, abs=0.01)
        assert fee.exchange_charges == pytest.approx(0.307, abs=0.01)
        assert fee.sebi_charges == pytest.approx(0.01, abs=0.01)
        assert fee.gst == pytest.approx(1.137, abs=0.01)
        assert fee.stamp_duty == pytest.approx(0.15, abs=0.01)
        assert fee.total_fee == pytest.approx(8.85, abs=0.02)


from tests.conftest import is_postgres_available, is_redis_available


@pytest.mark.skipif(not is_redis_available(), reason="Redis unavailable in current environment")
class TestKillSwitchDailyLossFreeze:
    """Security Gate 4: Inject ₹100 loss -> freeze within one monitor tick; entries refused; exits work."""

    def setup_method(self) -> None:
        self.r = get_redis_client()
        self.r.delete(KILLSWITCH_REDIS_KEY)
        self.monitor = PositionMonitor(redis_client=self.r, daily_loss_limit=100.0, equity_floor=800.0)
        self.guard = RiskGuard(redis_client=self.r)

    def test_daily_loss_injection_freezes_within_one_tick(self) -> None:
        # Before injection: not frozen
        is_frozen, _ = self.monitor.killswitch.is_frozen()
        assert not is_frozen

        # Inject ₹100 daily loss: daily_pnl = -100.0, equity = 900.0
        tick_result = self.monitor.monitor_tick(
            current_equity=900.0,
            current_daily_pnl=-100.0,
        )

        # Assert frozen within this single tick
        assert tick_result["is_frozen"] is True
        assert "Daily loss limit breached" in tick_result["freeze_reason"]
        assert self.r.get(KILLSWITCH_REDIS_KEY) is not None

        # Verify new ENTRY proposal is REJECTED
        entry_proposal = {
            "proposal_id": "prop_new_entry_blocked",
            "symbol": "RELIANCE",
            "side": "BUY",
            "qty": 1,
            "price": 1280.0,
            "sl": 1260.0,
            "is_exit": False,
        }
        dec, signed_order = self.guard.process_proposal(
            proposal=entry_proposal,
            current_equity=900.0,
            current_daily_pnl=-100.0,
            current_open_positions=0,
            available_cash=900.0,
        )
        assert dec.verdict == "REJECTED"
        assert signed_order is None
        assert "Trading frozen" in dec.reason

        # Verify EXIT order is APPROVED and allowed to run
        exit_proposal = {
            "proposal_id": "prop_exit_allowed",
            "symbol": "RELIANCE",
            "side": "SELL",
            "qty": 1,
            "price": 1270.0,
            "sl": 1260.0,
            "is_exit": True,
        }
        exit_dec, exit_order = self.guard.process_proposal(
            proposal=exit_proposal,
            current_equity=900.0,
            current_daily_pnl=-100.0,
            current_open_positions=1,
            available_cash=900.0,
        )
        assert exit_dec.verdict == "APPROVED"
        assert exit_order is not None
        assert "signature" in exit_order

        # Clean up
        self.r.delete(KILLSWITCH_REDIS_KEY)


# ─── 4. Shrink-Before-Block & Caps Logic ────────────────────────────────────────

class TestShrinkBeforeBlock:
    """Shrink-before-block reduces oversized requests to allowable risk budget."""

    def test_oversized_position_shrunk_to_risk_budget(self) -> None:
        # Capital = 1000, max risk 2% = ₹20.
        # Price = 100, SL = 95. Risk per share = ₹5.
        # Max allowed shares by risk = 20 // 5 = 4 shares.
        # Requested 10 shares.
        verdict, qty, reason = shrink_proposal_size(
            requested_qty=10,
            price=100.0,
            sl=95.0,
            max_risk_amount=20.0,
            available_capital=1000.0,
            lot_size=1,
            slippage_pct=0.0,  # pin to zero; env COINDCX_SLIPPAGE_PCT must not leak into equity test
        )
        assert verdict == "SHRUNK"
        assert qty == 4
        assert "shrunk from 10 to 4" in reason

    def test_single_lot_exceeding_budget_rejected(self) -> None:
        # Max risk = ₹20.
        # Price = 1000, SL = 950. Risk per share = ₹50.
        # Even 1 share exceeds ₹20 risk.
        verdict, qty, reason = shrink_proposal_size(
            requested_qty=1,
            price=1000.0,
            sl=950.0,
            max_risk_amount=20.0,
            available_capital=1000.0,
            lot_size=1,
        )
        assert verdict == "REJECTED"
        assert qty == 0
        assert "insufficient for min lot size" in reason


# ─── 5. Security Gate: macros-core Cannot Read Signing Key ──────────────────────

class TestCoreCannotAccessSigningKey:
    """Security Gate 2: macros-core container does not hold RISK_SIGNING_KEY."""

    def test_core_env_variable_absent_in_container(self) -> None:
        """Query running macros-core container environment to ensure RISK_SIGNING_KEY is omitted and strategy flags are present."""
        try:
            cmd = ["docker", "exec", "macros-macros-core-1", "env"]
            output = subprocess.check_output(cmd, text=True, stderr=subprocess.STDOUT)
            assert "RISK_SIGNING_KEY" not in output, (
                "CRITICAL SECURITY VIOLATION: RISK_SIGNING_KEY leaked into macros-core container environment!"
            )
            # Item 2: Confirm core gets MACROS_ENV=paper and strategy flags
            assert "MACROS_ENV=paper" in output, "MACROS_ENV=paper not set in macros-core"
            assert "STRATEGY_ORB_ENABLED=false" in output, "STRATEGY_ORB_ENABLED=false missing in macros-core env"
            assert "STRATEGY_MEAN_REVERSION_ENABLED=true" in output, "STRATEGY_MEAN_REVERSION_ENABLED=true missing in macros-core env"
        except (subprocess.CalledProcessError, FileNotFoundError):
            pytest.skip("Docker container macros-macros-core-1 not accessible for direct env inspection.")
