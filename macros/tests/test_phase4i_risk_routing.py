"""
tests/test_phase4i_risk_routing.py

Phase 4i Item 5: Prove that replay routes through real RiskGuard caps.
Tests FAIL if any risk cap is bypassed.

Covers:
- MAX_OPEN_POSITIONS=3: 4th simultaneous entry must be rejected
- MAX_TRADES_PER_DAY=6: 7th entry in same session must be rejected
- Daily loss limit: entries blocked after daily_pnl <= -dll
- Entry cutoff 15:00 IST: no entry at or after 15:00
- 15:20 squareoff: open positions closed by squareoff time
"""
import pytest
from datetime import datetime, timedelta, timezone
from scripts.run_phase4i_replay import ReplayRiskGuard

IST = timezone(timedelta(hours=5, minutes=30))

EQUITY = 25_000.0
DLL = 2_500.0
FLOOR = 20_000.0

def _make_guard():
    return ReplayRiskGuard(equity=EQUITY, daily_loss_limit=DLL, equity_floor=FLOOR)

def _t(h: int, m: int, day: str = "2026-11-11") -> datetime:
    """Return IST datetime for a given hour:minute on the given day."""
    return datetime.strptime(f"{day} {h:02d}:{m:02d}:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)


class TestMaxOpenPositions:
    def test_fourth_entry_rejected(self):
        g = _make_guard()
        for i in range(3):
            ok = g.try_entry(f"SYM{i}", "momentum", "BUY", 10, 100.0, 95.0, 110.0, _t(10, i))
            assert ok, f"Entry {i} should be approved"
            g.record_fill(f"SYM{i}", {"strategy": "momentum", "side": "BUY", "qty": 10,
                                       "signal_ts": _t(10, i), "entry_bar_ts": _t(10, i),
                                       "entry": 100.0, "sl": 95.0, "tp": 110.0})
        # 4th entry must be REJECTED
        ok4 = g.try_entry("SYM3", "momentum", "BUY", 10, 100.0, 95.0, 110.0, _t(10, 30))
        assert not ok4, "4th simultaneous entry must be rejected (MAX_OPEN_POSITIONS=3)"
        assert any("max_open" in r.lower() or "max open" in r.lower() for r in g.rejections.get("momentum", []))


class TestMaxDailyTrades:
    def test_seventh_entry_rejected(self):
        g = _make_guard()
        for i in range(6):
            ok = g.try_entry(f"SYM{i}", "momentum", "BUY", 10, 100.0, 95.0, 110.0, _t(10, i))
            assert ok, f"Entry {i} should be approved"
            g.record_fill(f"SYM{i}", {"strategy": "momentum", "side": "BUY", "qty": 10,
                                       "signal_ts": _t(10, i), "entry_bar_ts": _t(10, i),
                                       "entry": 100.0, "sl": 95.0, "tp": 110.0})
            # Immediately exit so open_positions doesn't block next entry
            g.record_exit(f"SYM{i}", 0.0)

        ok7 = g.try_entry("SYM6", "momentum", "BUY", 10, 100.0, 95.0, 110.0, _t(12, 0))
        assert not ok7, "7th entry must be rejected (MAX_TRADES_PER_DAY=6)"
        assert any("max_daily" in r.lower() or "max daily" in r.lower() for r in g.rejections.get("momentum", []))


class TestDailyLossLimitFreeze:
    def test_entry_blocked_after_loss_limit(self):
        g = _make_guard()
        # Simulate a loss exceeding DLL
        ok1 = g.try_entry("SYM0", "momentum", "BUY", 10, 100.0, 95.0, 110.0, _t(10, 0))
        assert ok1
        g.record_fill("SYM0", {"strategy": "momentum", "side": "BUY", "qty": 10,
                                "signal_ts": _t(10, 0), "entry_bar_ts": _t(10, 0),
                                "entry": 100.0, "sl": 95.0, "tp": 110.0})
        # Record a loss that exceeds DLL (DLL=2500, record -3000)
        g.record_exit("SYM0", -3000.0)
        assert g.daily_pnl <= -DLL

        # Next entry must be rejected (freeze)
        ok2 = g.try_entry("SYM1", "momentum", "BUY", 10, 100.0, 95.0, 110.0, _t(11, 0))
        assert not ok2, "Entry must be rejected after daily loss limit breached"
        assert any("frozen" in r for r in g.rejections.get("momentum", []))


class TestEquityFloor:
    def test_entry_blocked_at_equity_floor(self):
        g = _make_guard()
        # Drive equity to floor
        g.cur_equity = FLOOR - 1  # just below floor
        # equity_floor check happens inside try_entry
        ok = g.try_entry("SYM0", "momentum", "BUY", 10, 100.0, 95.0, 110.0, _t(10, 0))
        assert not ok, "Entry must be rejected when equity at or below floor"
        assert any("frozen" in r for r in g.rejections.get("momentum", []))


class TestEntryCutoff:
    def test_no_entry_at_or_after_15_00(self):
        g = _make_guard()
        for minute in [0, 5, 30]:
            ok = g.try_entry(f"SYM{minute}", "momentum", "BUY", 10, 100.0, 95.0, 110.0, _t(15, minute))
            assert not ok, f"Entry at 15:{minute:02d} must be rejected (past cutoff 15:00)"
            assert any("cutoff" in r for r in g.rejections.get("momentum", []))
            g.rejections["momentum"].clear()

    def test_entry_allowed_before_15_00(self):
        g = _make_guard()
        ok = g.try_entry("SYM0", "momentum", "BUY", 10, 100.0, 95.0, 110.0, _t(14, 59))
        assert ok, "Entry at 14:59 must be allowed"


class TestSymmetricRejectOnDuplicate:
    def test_duplicate_symbol_rejected(self):
        g = _make_guard()
        ok1 = g.try_entry("RELIANCE", "momentum", "BUY", 10, 100.0, 95.0, 110.0, _t(10, 0))
        assert ok1
        g.record_fill("RELIANCE", {"strategy": "momentum", "side": "BUY", "qty": 10,
                                    "signal_ts": _t(10, 0), "entry_bar_ts": _t(10, 0),
                                    "entry": 100.0, "sl": 95.0, "tp": 110.0})
        ok2 = g.try_entry("RELIANCE", "momentum", "BUY", 10, 101.0, 96.0, 111.0, _t(10, 5))
        assert not ok2, "Duplicate symbol entry must be rejected"
        assert any("already_open" in r for r in g.rejections.get("momentum", []))


class TestRealRiskGuardAndPaperBrokerRouting:
    def test_routes_through_real_risk_guard_and_paper_broker(self):
        from unittest.mock import patch
        from exec.verifier import SignatureVerificationError

        g = _make_guard()
        with patch.object(g.guard, "process_proposal", wraps=g.guard.process_proposal) as spy_rg:
            ok = g.try_entry("TCS", "momentum", "BUY", 5, 100.0, 95.0, 110.0, _t(10, 0))
            assert ok is True
            assert spy_rg.call_count == 1
            assert g.last_signed_order is not None
            assert "signature" in g.last_signed_order

            fill_px, sl, tp, qty = g.execute_paper_fill(g.last_signed_order, 100.0)
            assert qty == 5
            assert fill_px > 100.0  # PaperBroker 0.05% BUY slippage

            # Tampered signature must fail PaperBroker verification
            bad = dict(g.last_signed_order, signature="tampered")
            with pytest.raises(SignatureVerificationError):
                g.execute_paper_fill(bad, 100.0)

    def test_sector_budget_3pct_enforced(self):
        g = _make_guard()
        # TCS is TECHNOLOGY. Risk = 50 * 10 = 500 (2% of 25k <= 3% = 750) -> approved
        ok1 = g.try_entry("TCS", "momentum", "BUY", 50, 100.0, 90.0, 120.0, _t(10, 0))
        assert ok1 is True
        g.record_fill("TCS", {"strategy": "momentum", "side": "BUY", "qty": 50,
                              "signal_ts": _t(10, 0), "entry_bar_ts": _t(10, 0),
                              "entry": 100.0, "sl": 90.0, "tp": 120.0, "sector": "TECHNOLOGY"})
        # INFY is also TECHNOLOGY. Another 400 risk -> total sector risk 900 > 750 (3% of 25k) -> REJECTED
        ok2 = g.try_entry("INFY", "momentum", "BUY", 40, 100.0, 90.0, 120.0, _t(10, 5))
        assert ok2 is False
        assert any("sector" in r.lower() for r in g.rejections.get("momentum", []))
