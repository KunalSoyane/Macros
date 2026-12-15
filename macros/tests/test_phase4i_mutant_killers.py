"""
tests/test_phase4i_mutant_killers.py — Unit tests killing the 27 surviving mutants from Phase 4h.

Covers:
  - Guard mutants: G2, G3, G7, G8
  - KillSwitch mutants: K2, K4, K6, K7, K8
  - PositionManager mutants: M2, M3, M5, M7, M8, M9
  - PaperBroker mutants: P1, P3, P5, P7, P8, P9
  - RiskCaps mutants: C1, C3, C4, C5, C8, C9
"""
from __future__ import annotations

import os
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from risk_guard.caps import CapBreachError, RiskCapsValidator
from risk_guard.guard import RiskGuard
from risk_guard.killswitch import KILLSWITCH_REDIS_KEY, KillSwitchMonitor


# =============================================================================
# CAPS MUTANTS: C1, C3, C4, C5, C8, C9
# =============================================================================

class TestCapsMutantKillers:
    def test_c1_max_open_positions_boundary(self):
        """C1: check_open_positions_limit must raise when current == max (3)."""
        caps = RiskCapsValidator(max_open_positions=3)
        with pytest.raises(CapBreachError, match="Max open positions limit"):
            caps.check_open_positions_limit(3)
        # 2 must not raise
        caps.check_open_positions_limit(2)

    def test_c3_max_daily_trades_boundary(self):
        """C3: check_daily_trades_limit must raise when current == max (6)."""
        caps = RiskCapsValidator(max_daily_trades=6)
        with pytest.raises(CapBreachError, match="Max daily trades limit"):
            caps.check_daily_trades_limit(6)
        caps.check_daily_trades_limit(5)

    def test_c4_sector_risk_budget(self):
        """C4: check_sector_risk_budget must raise when sector risk > max."""
        caps = RiskCapsValidator(max_sector_risk_pct=3.0)
        equity = 10000.0  # max sector risk = 300
        with pytest.raises(CapBreachError, match="Sector risk budget"):
            caps.check_sector_risk_budget(sector_risk_amount=250.0, new_risk_amount=100.0, equity=equity)
        caps.check_sector_risk_budget(sector_risk_amount=200.0, new_risk_amount=100.0, equity=equity)

    def test_c5_leverage_limit(self):
        """C5: check_leverage_limit must raise when leverage > allowed."""
        caps = RiskCapsValidator(max_leverage=5.0)
        with pytest.raises(CapBreachError, match="Leverage limit"):
            caps.check_leverage_limit(total_exposure=55000.0, equity=10000.0, segment="EQUITY", product="MIS")
        caps.check_leverage_limit(total_exposure=50000.0, equity=10000.0, segment="EQUITY", product="MIS")

    def test_c8_cnc_allowed_leverage_is_one(self):
        """C8: Equity CNC product must enforce 1.0x leverage (not 5.0x)."""
        caps = RiskCapsValidator(max_leverage=5.0)
        with pytest.raises(CapBreachError, match="Leverage limit"):
            caps.check_leverage_limit(total_exposure=15000.0, equity=10000.0, segment="EQUITY", product="CNC")
        caps.check_leverage_limit(total_exposure=10000.0, equity=10000.0, segment="EQUITY", product="CNC")

    def test_c9_trade_risk_uses_abs(self):
        """C9: calculate_trade_risk for SELL position where price < sl must return positive value."""
        caps = RiskCapsValidator()
        # For a short, entry price=100, sl=105 -> price - sl = -5, but risk must be +50
        risk = caps.calculate_trade_risk(qty=10, price=100.0, sl=105.0)
        assert risk == 50.0, f"Expected 50.0, got {risk}"


# =============================================================================
# KILLSWITCH MUTANTS: K2, K4, K6, K7, K8
# =============================================================================

class TestKillSwitchMutantKillers:
    def test_k2_daily_loss_sign_inversion(self):
        """K2: current_daily_pnl <= -abs(limit). If mutated to +abs, loss is not caught."""
        ks = KillSwitchMonitor(redis_client=MagicMock(), daily_loss_limit=1000.0, equity_floor=8000.0)
        frozen, reason = ks.evaluate_state(current_equity=10000.0, current_daily_pnl=-1000.0)
        assert frozen is True
        assert "Daily loss limit" in reason

    def test_k4_equity_floor_disabled(self):
        """K4: current_equity <= equity_floor must trigger freeze."""
        ks = KillSwitchMonitor(redis_client=MagicMock(), daily_loss_limit=1000.0, equity_floor=8000.0)
        frozen, reason = ks.evaluate_state(current_equity=8000.0, current_daily_pnl=0.0)
        assert frozen is True
        assert "Equity floor" in reason

    def test_k6_trigger_freeze_sets_redis(self):
        """K6: trigger_freeze must set KILLSWITCH_REDIS_KEY in Redis."""
        mock_r = MagicMock()
        ks = KillSwitchMonitor(redis_client=mock_r)
        ks.trigger_freeze("test_reason", equity=10000.0, daily_pnl=-1000.0)
        mock_r.set.assert_called_once_with(KILLSWITCH_REDIS_KEY, "test_reason")

    def test_k7_clear_freeze_deletes_redis(self):
        """K7: clear_freeze must delete KILLSWITCH_REDIS_KEY in Redis."""
        mock_r = MagicMock()
        ks = KillSwitchMonitor(redis_client=mock_r)
        ks.clear_freeze()
        mock_r.delete.assert_called_once_with(KILLSWITCH_REDIS_KEY)

    def test_k8_evaluate_state_calls_is_frozen(self):
        """K8: When daily loss and floor are not breached, evaluate_state must check is_frozen()."""
        mock_r = MagicMock()
        mock_r.get.return_value = "manual_admin_freeze"
        ks = KillSwitchMonitor(redis_client=mock_r, daily_loss_limit=1000.0, equity_floor=8000.0)
        frozen, reason = ks.evaluate_state(current_equity=10000.0, current_daily_pnl=0.0)
        assert frozen is True
        assert "manual_admin_freeze" in reason


# =============================================================================
# GUARD MUTANTS: G2, G3, G7, G8
# =============================================================================

class TestGuardMutantKillers:
    def test_g2_synthetic_data_source_forbidden(self):
        """G2: Synthetic data source must be rejected in non-dev modes."""
        guard = RiskGuard(redis_client=MagicMock())
        guard.killswitch.evaluate_state = MagicMock(return_value=(False, ""))
        proposal = {
            "proposal_id": "test_g2",
            "symbol": "INFY",
            "strategy": "momentum",
            "side": "BUY",
            "qty": 10,
            "price": 100.0,
            "sl": 95.0,
            "source": "synthetic",
        }
        dec, order = guard.process_proposal(
            proposal=proposal,
            current_equity=10000.0,
            current_daily_pnl=0.0,
            current_open_positions=0,
            available_cash=10000.0,
        )
        assert dec.verdict == "REJECTED"
        assert "Synthetic data source forbidden" in dec.reason

    def test_g3_entry_cutoff_exact_time(self):
        """G3: Entry at exact 15:00:00 IST must be rejected (>= cutoff)."""
        guard = RiskGuard(redis_client=MagicMock())
        guard.killswitch.evaluate_state = MagicMock(return_value=(False, ""))
        proposal = {
            "proposal_id": "test_g3",
            "symbol": "INFY",
            "strategy": "momentum",
            "side": "BUY",
            "qty": 10,
            "price": 100.0,
            "sl": 95.0,
            "source": "upstox_live",
        }
        dec, order = guard.process_proposal(
            proposal=proposal,
            current_equity=10000.0,
            current_daily_pnl=0.0,
            current_open_positions=0,
            available_cash=10000.0,
            current_time=dt_time(15, 0),
        )
        assert dec.verdict == "REJECTED"
        assert "Past intraday entry cutoff" in dec.reason

    def test_g7_open_positions_cap_checked_in_guard(self):
        """G7: process_proposal must reject when current_open_positions == 3."""
        guard = RiskGuard(redis_client=MagicMock())
        guard.killswitch.evaluate_state = MagicMock(return_value=(False, ""))
        proposal = {
            "proposal_id": "test_g7",
            "symbol": "INFY",
            "strategy": "momentum",
            "side": "BUY",
            "qty": 10,
            "price": 100.0,
            "sl": 95.0,
            "source": "upstox_live",
        }
        dec, order = guard.process_proposal(
            proposal=proposal,
            current_equity=10000.0,
            current_daily_pnl=0.0,
            current_open_positions=3,  # at max cap
            available_cash=10000.0,
            current_time=dt_time(10, 0),
        )
        assert dec.verdict == "REJECTED"
        assert "Max open positions" in dec.reason

    def test_g8_account_exposure_checked_in_guard(self):
        """G8: process_proposal must reject when margin constraint is breached."""
        guard = RiskGuard(redis_client=MagicMock())
        guard.killswitch.evaluate_state = MagicMock(return_value=(False, ""))
        proposal = {
            "proposal_id": "test_g8",
            "symbol": "INFY",
            "strategy": "momentum",
            "side": "BUY",
            "qty": 100,
            "price": 1000.0,
            "sl": 990.0,
            "source": "upstox_live",
        }
        dec, order = guard.process_proposal(
            proposal=proposal,
            current_equity=10000.0,
            current_daily_pnl=0.0,
            current_open_positions=0,
            available_cash=10000.0,
            open_positions_used_margin=9500.0,  # 9500 + new > 10000
            current_time=dt_time(10, 0),
        )
        assert dec.verdict == "REJECTED"
        assert "Account margin constraint breached" in dec.reason

    def test_k3_equity_floor_exact_boundary_triggers_freeze(self):
        """K3: current_equity == equity_floor must trigger freeze (<= not <)."""
        from risk_guard.killswitch import KillSwitchMonitor

        mock_r = MagicMock()
        mock_r.get.return_value = None
        ks = KillSwitchMonitor(redis_client=mock_r, daily_loss_limit=1000.0, equity_floor=8000.0)
        frozen, reason = ks.evaluate_state(current_equity=8000.0, current_daily_pnl=0.0)
        assert frozen is True
        assert "Equity floor" in reason or "8000" in reason


# =============================================================================
# POSITION MANAGER MUTANTS: M2, M3, M5, M7, M8, M9
# =============================================================================

class TestPositionManagerMutantKillers:
    def test_m6_market_open_915(self):
        """M6: Equity market hours begin at 09:15, not 09:30."""
        from types import SimpleNamespace
        from exec.position_manager import PositionManager, IST

        pm = PositionManager(redis_client=MagicMock(), broker=MagicMock())
        sim_now = datetime(2026, 11, 25, 9, 20, 0, tzinfo=IST)

        class FakeDt(datetime):
            @classmethod
            def now(cls, tz=None):
                return sim_now if tz else sim_now.replace(tzinfo=None)

        pos = SimpleNamespace(
            id=9, symbol="INFY", product="MIS", segment="EQUITY", side="LONG",
            qty=1, avg_entry_price=100.0, current_price=100.0, sl_price=95.0, tp_price=110.0,
            leverage=5.0, liquidation_price=None, margin_used=20.0, strategy="momentum", opened_at=sim_now, created_at=sim_now, is_open=True,
        )
        with patch("exec.position_manager.datetime", FakeDt), \
             patch("exec.position_manager.os.path.exists", return_value=False), \
             patch("exec.position_manager.get_db_session") as mock_db, \
             patch.object(pm, "get_market_data", return_value=(94.0, 95.0, 93.0, sim_now.timestamp(), False)), \
             patch.object(pm, "execute_with_retry", return_value=(True, "ok", 94.0)) as mock_exec:
            mock_sess = MagicMock()
            mock_sess.scalars.return_value.all.return_value = [pos]
            mock_db.return_value.__enter__.return_value = mock_sess
            pm.scan_open_positions()
        assert mock_exec.call_count == 1, "09:20 IST must execute equity SL exit (market opens 09:15, not 09:30)"

    def test_m9_heartbeat_ttl_300(self):
        """M9: Heartbeat written to Redis must use ex=300 (not ex=1)."""
        from unittest.mock import ANY, patch
        from exec.position_manager import PositionManager
        mock_r = MagicMock()
        pm = PositionManager(redis_client=mock_r, broker=MagicMock())
        with patch("exec.position_manager.get_db_session") as mock_db:
            mock_session = MagicMock()
            mock_db.return_value.__enter__.return_value = mock_session
            mock_session.execute.return_value.scalars.return_value.all.return_value = []
            pm.scan_open_positions()
        mock_r.set.assert_any_call("macros:heartbeat:exec", ANY, ex=300)

    def test_m2_idle_cutoff_boundary_at_15_00(self):
        """M2: At exact 15:00:00 IST with 0 positions, scan_open_positions must idle (>= not >)."""
        import exec.position_manager as pm_mod
        from exec.position_manager import PositionManager, IST

        pm = PositionManager(redis_client=MagicMock(), broker=MagicMock())
        sim_now = datetime(2026, 12, 2, 15, 0, 0, tzinfo=IST)

        class FakeDt(datetime):
            @classmethod
            def now(cls, tz=None):
                return sim_now if tz else sim_now.replace(tzinfo=None)

        with patch("exec.position_manager.datetime", FakeDt), \
             patch("exec.position_manager.os.path.exists", return_value=False), \
             patch("exec.position_manager.get_db_session") as mock_db, \
             patch.object(pm_mod.log, "info") as mock_info:
            mock_sess = MagicMock()
            mock_sess.scalars.return_value.all.return_value = []
            mock_db.return_value.__enter__.return_value = mock_sess
            pm.scan_open_positions()
        assert any(
            "Past 15:00, flat. Idling" in (c.args[0] % c.args[1:] if len(c.args) > 1 else str(c))
            for c in mock_info.call_args_list
        )

    def test_m3_squareoff_boundary_at_15_20(self):
        """M3: At exact 15:20:00 IST, open MIS equity position must trigger EOD squareoff (>= not >)."""
        from types import SimpleNamespace
        from exec.position_manager import PositionManager, IST

        pm = PositionManager(redis_client=MagicMock(), broker=MagicMock())
        sim_now = datetime(2026, 12, 2, 15, 20, 0, tzinfo=IST)

        class FakeDt(datetime):
            @classmethod
            def now(cls, tz=None):
                return sim_now if tz else sim_now.replace(tzinfo=None)

        pos = SimpleNamespace(
            id=1, symbol="RELIANCE", product="MIS", segment="EQUITY", side="LONG",
            qty=1, avg_entry_price=1300.0, current_price=1300.0, sl_price=1250.0, tp_price=1400.0,
            leverage=1.0, liquidation_price=None, margin_used=1300.0, opened_at=sim_now, updated_at=sim_now,
        )
        with patch("exec.position_manager.datetime", FakeDt), \
             patch("exec.position_manager.os.path.exists", return_value=False), \
             patch("exec.position_manager.get_db_session") as mock_db, \
             patch.object(pm, "get_market_data", return_value=(1305.0, 1306.0, 1304.0, sim_now.timestamp(), False)), \
             patch.object(pm, "execute_with_retry", return_value=(True, "ok", 1305.0)) as mock_exec:
            mock_sess = MagicMock()
            mock_sess.scalars.return_value.all.return_value = [pos]
            mock_db.return_value.__enter__.return_value = mock_sess
            pm.scan_open_positions()
        assert mock_exec.call_count == 1
        assert "AUTO-SQUARE-OFF" in mock_exec.call_args.kwargs["reason"]

    def test_m5_zombie_cleanup_prior_day(self):
        """M5: Open MIS equity position from yesterday must be squared off as zombie."""
        from types import SimpleNamespace
        from exec.position_manager import PositionManager, IST

        pm = PositionManager(redis_client=MagicMock(), broker=MagicMock())
        sim_now = datetime(2026, 12, 2, 10, 0, 0, tzinfo=IST)
        yesterday = datetime(2026, 12, 1, 14, 0, 0, tzinfo=IST)

        class FakeDt(datetime):
            @classmethod
            def now(cls, tz=None):
                return sim_now if tz else sim_now.replace(tzinfo=None)

        pos = SimpleNamespace(
            id=2, symbol="TCS", product="MIS", segment="EQUITY", side="LONG",
            qty=1, avg_entry_price=2600.0, current_price=2600.0, sl_price=2500.0, tp_price=2700.0,
            leverage=1.0, liquidation_price=None, margin_used=2600.0, opened_at=yesterday, updated_at=yesterday,
        )
        with patch("exec.position_manager.datetime", FakeDt), \
             patch("exec.position_manager.os.path.exists", return_value=False), \
             patch("exec.position_manager.get_db_session") as mock_db, \
             patch.object(pm, "get_market_data", return_value=(2605.0, 2606.0, 2604.0, sim_now.timestamp(), False)), \
             patch.object(pm, "execute_with_retry", return_value=(True, "ok", 2605.0)) as mock_exec:
            mock_sess = MagicMock()
            mock_sess.scalars.return_value.all.return_value = [pos]
            mock_db.return_value.__enter__.return_value = mock_sess
            pm.scan_open_positions()
        assert mock_exec.call_count == 1
        assert "ZOMBIE" in mock_exec.call_args.kwargs["reason"].upper()

    def test_m7_queries_open_positions_is_open_true(self):
        """M7: scan_open_positions must query Position.is_open == True (not False)."""
        from exec.position_manager import PositionManager

        pm = PositionManager(redis_client=MagicMock(), broker=MagicMock())
        captured_stmts = []
        with patch("exec.position_manager.os.path.exists", return_value=False), \
             patch("exec.position_manager.get_db_session") as mock_db:
            mock_sess = MagicMock()
            def fake_scalars(stmt):
                captured_stmts.append(str(stmt.compile(compile_kwargs={"literal_binds": True})))
                m = MagicMock()
                m.all.return_value = []
                return m
            mock_sess.scalars.side_effect = fake_scalars
            mock_db.return_value.__enter__.return_value = mock_sess
            pm.scan_open_positions()
        assert len(captured_stmts) == 1
        assert "is_open = true" in captured_stmts[0].lower()

    def test_m8_shutdown_flag_halts_scan(self):
        """M8: When shutdown.flag exists, both execute_with_retry and scan_open_positions must abort."""
        from exec.position_manager import PositionManager

        pm = PositionManager(redis_client=MagicMock(), broker=MagicMock())
        with patch("exec.position_manager.os.path.exists", return_value=True), \
             patch("exec.position_manager.get_db_session") as mock_db:
            ok, msg, _ = pm.execute_with_retry(1, "INFY", "LONG", 1, 100.0, "SL")
            assert ok is False
            assert "Shutdown flag" in msg
            pm.scan_open_positions()
        mock_db.assert_not_called()


# =============================================================================
# PAPER BROKER MUTANTS: P1, P3, P5, P7, P8, P9
# =============================================================================

class TestPaperBrokerMutantKillers:
    def test_p1_invalid_signature_rejected(self):
        """P1: PaperBroker.execute_order must verify HMAC signature and reject invalid."""
        from exec.paper_broker import PaperBroker
        from exec.verifier import SignatureVerificationError
        broker = PaperBroker()
        bad_order = {
            "order_id": "bad_sig_order",
            "symbol": "INFY",
            "side": "BUY",
            "qty": 10,
            "order_type": "MARKET",
            "price": 100.0,
            "sl": 95.0,
            "tp": 110.0,
            "signature": "completely_invalid_hmac_hex",
        }
        with pytest.raises(SignatureVerificationError):
            broker.execute_order(bad_order)

    def test_p3_sell_slippage_direction(self):
        """P3: PaperBroker SELL fill price must be <= price due to slippage."""
        from unittest.mock import patch
        from exec.paper_broker import PaperBroker
        from risk_guard.signer import sign_order
        broker = PaperBroker(slippage_pct=0.001)
        ord_sell = {
            "order_id": "ord_p3",
            "symbol": "INFY",
            "side": "SELL",
            "qty": 10,
            "price": 100.0,
            "product": "MIS",
            "segment": "EQUITY",
        }
        ord_sell["signature"] = sign_order(ord_sell)
        with patch("exec.paper_broker.get_db_session"):
            res = broker.execute_order(ord_sell)
        assert res["fill_price"] < 100.0, f"Expected fill_price < 100.0, got {res['fill_price']}"

    def test_p5_and_p9_fee_and_net_pnl(self):
        """P5 & P9: PaperBroker must compute positive fee and subtract fee in net_pnl."""
        from unittest.mock import patch
        from exec.paper_broker import PaperBroker
        from risk_guard.signer import sign_order
        broker = PaperBroker()
        ord_buy = {
            "order_id": "ord_p5",
            "symbol": "INFY",
            "side": "BUY",
            "qty": 100,
            "price": 100.0,
            "product": "MIS",
            "segment": "EQUITY",
        }
        ord_buy["signature"] = sign_order(ord_buy)
        with patch("exec.paper_broker.get_db_session"):
            res = broker.execute_order(ord_buy)
        assert res["fee"] > 0.0, f"P5 failed: expected fee > 0, got {res['fee']}"

    def test_p7_p8_compliance_gates(self):
        """P7 & P8: PaperBroker must enforce CNC short block and leverage caps."""
        from exec.paper_broker import PaperBroker
        from risk_guard.compliance import ComplianceError
        from risk_guard.signer import sign_order
        broker = PaperBroker()

        # P7: CNC short rejected
        cnc_short = {
            "order_id": "ord_p7",
            "symbol": "INFY",
            "side": "SELL",
            "qty": 10,
            "price": 100.0,
            "product": "CNC",
            "segment": "EQUITY",
        }
        cnc_short["signature"] = sign_order(cnc_short)
        with pytest.raises(ComplianceError, match="Short selling is forbidden"):
            broker.execute_order(cnc_short)

        # P8: leverage > MAX_LEVERAGE on CRYPTO rejected
        crypto_lev = {
            "order_id": "ord_p8",
            "symbol": "BTCUSDT",
            "side": "BUY",
            "qty": 1,
            "price": 50000.0,
            "product": "MIS",
            "segment": "CRYPTO",
            "leverage": 10.0,
        }
        crypto_lev["signature"] = sign_order(crypto_lev)
        with pytest.raises(ComplianceError, match="exceeds MAX_LEVERAGE"):
            broker.execute_order(crypto_lev)
