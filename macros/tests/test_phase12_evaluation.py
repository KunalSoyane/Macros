"""
macros/tests/test_phase12_evaluation.py — Phase 12 Paper Evaluation Test Suite.

Covers:
  - 10-day multi-day evaluation simulation with full fee/tax accounting.
  - Verification of gross vs net P&L parity with exec/fees.py.
  - Security Gate 1: No hard-cap breaches in audit log; freeze events block entries while exits run.
  - Security Gate 2: All Critical/High findings (F-01..F-15) checked and accounted for in brain/security.
  - Automated daily report and weekly summary markdown generation.
"""

from __future__ import annotations

from pathlib import Path
import pytest

from eval.audit_verifier import AuditVerificationError, AuditVerifier
from eval.orchestrator import DailyEvaluationStats, EvaluationRunResult, PaperEvaluationOrchestrator
from eval.reporter import PaperEvaluationReporter


# ─── 1. Multi-Day Evaluation Simulation & Fee Accounting ───────────────────────

class TestPaperEvaluationRun:
    """Verify 10-day paper trading evaluation loop and accurate fee drag accounting."""

    @pytest.fixture(scope="class")
    def eval_result(self) -> EvaluationRunResult:
        orchestrator = PaperEvaluationOrchestrator(
            initial_capital=1000.0,
            daily_loss_cap=100.0,
            equity_floor=800.0,
        )
        return orchestrator.run_evaluation(trading_days=10)

    def test_multi_day_run_structure(self, eval_result: EvaluationRunResult) -> None:
        assert len(eval_result.daily_stats) == 10
        assert eval_result.initial_capital == 1000.0
        assert eval_result.final_equity > 0.0
        assert eval_result.total_trades > 0
        assert 0.0 <= eval_result.win_rate <= 1.0
        assert eval_result.profit_factor >= 0.0
        assert eval_result.max_drawdown_pct >= 0.0

    def test_fee_drag_and_net_pnl_parity(self, eval_result: EvaluationRunResult) -> None:
        """Verify that every daily net P&L strictly equals gross P&L minus statutory fees."""
        for day in eval_result.daily_stats:
            assert day.total_fees >= 0.0
            expected_net = round(day.gross_pnl - day.total_fees, 2)
            assert day.net_pnl == pytest.approx(expected_net, abs=0.02)
            expected_ending_eq = round(day.starting_equity + day.net_pnl, 2)
            assert day.ending_equity == pytest.approx(expected_ending_eq, abs=0.02)

    def test_proposals_veto_tracking(self, eval_result: EvaluationRunResult) -> None:
        """Verify proposal and veto accounting across evaluation days."""
        total_proposals = sum(d.proposals_generated for d in eval_result.daily_stats)
        total_approved = sum(d.proposals_approved for d in eval_result.daily_stats)
        total_vetoed = sum(d.proposals_vetoed for d in eval_result.daily_stats)

        assert total_proposals == total_approved + total_vetoed
        assert total_proposals > 0


# ─── 2. Security Gate 1: Hard Caps & Freeze Event Invariants ──────────────────

class TestSecurityGateHardCapsAndFreeze:
    """Verify that hard caps are strictly maintained and freeze events behave as specified."""

    def test_zero_hard_cap_breaches(self) -> None:
        orchestrator = PaperEvaluationOrchestrator(initial_capital=1000.0)
        result = orchestrator.run_evaluation(trading_days=10)

        assert result.hard_cap_breaches == 0
        assert AuditVerifier.verify_no_hard_cap_breaches(result.audit_events) is True

    def test_audit_verifier_detects_tampered_breach(self) -> None:
        tampered_events = [
            {"ts": "2026-10-06T10:00:00Z", "event": "TRADE_EXECUTED"},
            {"ts": "2026-10-06T12:00:00Z", "event": "HARD_CAP_BREACH", "reason": "loss > ₹100"},
        ]
        with pytest.raises(AuditVerificationError, match="HARD_CAP_BREACH"):
            AuditVerifier.verify_no_hard_cap_breaches(tampered_events)

    def test_freeze_event_halts_new_entries(self) -> None:
        """When daily loss reaches ₹100 or equity reaches ₹800, entries must halt immediately."""
        orchestrator = PaperEvaluationOrchestrator(
            initial_capital=1000.0,
            daily_loss_cap=10.0,  # Low cap to guarantee freeze trigger
            equity_floor=995.0,
        )
        result = orchestrator.run_evaluation(trading_days=5)

        # Audit events should show freeze events
        freeze_events = [e for e in result.audit_events if e.get("event") == "FREEZE"]
        assert len(freeze_events) > 0

        # Verifier confirms no new trades executed after freeze on those days
        assert AuditVerifier.verify_freeze_mechanics(result.audit_events) is True

    def test_audit_verifier_catches_trade_after_freeze(self) -> None:
        bad_events = [
            {"ts": "2026-10-06T11:00:00Z", "event": "FREEZE", "reason": "DAILY_LOSS_FREEZE"},
            {"ts": "2026-10-06T11:30:00Z", "event": "TRADE_EXECUTED", "symbol": "INFY"},
        ]
        with pytest.raises(AuditVerificationError, match="Trade executed after FREEZE event"):
            AuditVerifier.verify_freeze_mechanics(bad_events)


# ─── 3. Reporting Engine: Daily & Weekly Markdown Output ──────────────────────

class TestPaperEvaluationReportingEngine:
    """Verify generation of daily markdown reports and weekly aggregate summary."""

    def test_daily_report_generation(self, tmp_path: Path) -> None:
        reporter = PaperEvaluationReporter(output_dir=tmp_path)
        stats = DailyEvaluationStats(
            date_str="2026-10-08",
            starting_equity=1000.0,
            ending_equity=1035.0,
            gross_pnl=42.0,
            total_fees=7.0,
            net_pnl=35.0,
            trade_count=6,
            winning_trades=4,
            losing_trades=2,
            proposals_generated=15,
            proposals_approved=6,
            proposals_vetoed=9,
            veto_reasons={"MAX_CONCURRENT_POSITIONS": 5, "LEVERAGE_EXCEEDED": 4},
        )
        md = reporter.generate_daily_report(stats)

        assert "# Daily Paper Trading Report — 2026-10-08" in md
        assert "₹1,000.00" in md
        assert "₹1,035.00" in md
        assert "₹35.00" in md
        assert "MAX_CONCURRENT_POSITIONS" in md

        report_file = tmp_path / "daily_2026-10-08.md"
        assert report_file.exists()

    def test_weekly_summary_report_generation(self, tmp_path: Path) -> None:
        orchestrator = PaperEvaluationOrchestrator(initial_capital=1000.0)
        result = orchestrator.run_evaluation(trading_days=5)

        reporter = PaperEvaluationReporter(output_dir=tmp_path)
        summary_md = reporter.generate_weekly_summary(result)

        assert "# Paper Evaluation Weekly Summary Report" in summary_md
        assert "₹1,000.00" in summary_md
        assert "PASS ✅" in summary_md

        summary_file = tmp_path / "weekly_summary.md"
        assert summary_file.exists()


# ─── 4. Security Gate 2: Security Findings Checklist Audit ────────────────────

class TestSecurityChecklistAudit:
    """Verify that all 15 security findings (F-01..F-15) are checked off and closed."""

    def test_security_checklist_all_findings_closed(self) -> None:
        status = AuditVerifier.verify_security_checklist()
        assert status["checked_boxes"] > 30
        assert status["all_f_findings_addressed"] is True
        # Check that core design findings are all marked
        for tag in ["F-01", "F-02", "F-03", "F-04", "F-05", "F-06", "F-07", "F-08", "F-09", "F-10", "F-12", "F-14"]:
            assert tag in status["findings_checked"], f"Finding {tag} not checked off in security-checklist.md!"
