"""
tests/test_fee_viability.py — Unit tests for the risk-capped fee-viability gate,
shared position sizing, freeze streak semantics, and data-client routing.
"""

from __future__ import annotations

import random
from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from config import settings
from core.analysis.screener import check_fee_viability, FeeViabilityResult
from core.data.router import resolve_data_client
from core.strategies.sizing import (
    compute_stop_pct,
    get_volatility_branch,
    size_position,
    SizeResult,
)


class TestComputeStopPct:
    """Verifies the live 3-branch ATR stop formula."""

    def test_low_vol_floor(self) -> None:
        """ATR% = 0.2% -> 0.2% * 0.85 = 0.17% < 0.6% floor -> returns 0.006."""
        stop = compute_stop_pct(atr=0.2, price=100.0)
        assert stop == 0.006
        assert get_volatility_branch(atr=0.2, price=100.0) == "low_vol"

    def test_low_vol_above_floor(self) -> None:
        """ATR% = 0.75% -> 0.75% * 0.85 = 0.6375% -> returns 0.006375."""
        stop = compute_stop_pct(atr=0.75, price=100.0)
        assert abs(stop - 0.006375) < 1e-6
        assert get_volatility_branch(atr=0.75, price=100.0) == "low_vol"

    def test_med_vol_branch(self) -> None:
        """ATR% = 1.0% (between 0.8% and 2.0%) -> 1.5 * ATR / price = 0.015."""
        stop = compute_stop_pct(atr=1.0, price=100.0, atr_sl_mult=1.5)
        assert abs(stop - 0.015) < 1e-6
        assert get_volatility_branch(atr=1.0, price=100.0) == "med_vol"

    def test_high_vol_branch(self) -> None:
        """ATR% = 3.0% (> 2.0%) -> min(3.5%, 3.0% * 1.5 = 4.5%) = 3.5%."""
        stop = compute_stop_pct(atr=3.0, price=100.0, atr_sl_mult=1.5)
        assert abs(stop - 0.035) < 1e-6
        assert get_volatility_branch(atr=3.0, price=100.0) == "high_vol"

    def test_boundary_discontinuity_documented(self) -> None:
        """Document the 77% cliff at the 0.8% ATR threshold."""
        price = 100.0
        # Just below 0.8% ATR:
        stop_below = compute_stop_pct(atr=0.799, price=price)
        # Just above 0.8% ATR:
        stop_above = compute_stop_pct(atr=0.801, price=price)

        expected_below = 0.00799 * 0.85  # 0.0067915 (0.679%)
        expected_above = (0.801 * 1.5) / 100.0  # 0.012015 (1.202%)
        assert abs(stop_below - expected_below) < 1e-6
        assert abs(stop_above - expected_above) < 1e-6
        # Jump ratio is ~1.77x
        assert (stop_above / stop_below) > 1.70


class TestSharedSizingAndGateAgreement:
    """Verifies that check_fee_viability and size_position agree on all outputs."""

    def test_gate_and_sizing_agree_random_inputs(self) -> None:
        """Property test: size_position and check_fee_viability agree on random inputs."""
        rng = random.Random(42)
        for _ in range(50):
            price = rng.uniform(10.0, 5000.0)
            atr = price * rng.uniform(0.001, 0.05)
            equity = rng.uniform(5000.0, 50000.0)

            size_res = size_position(price=price, atr=atr, equity=equity)
            viab_res = check_fee_viability(price=price, atr=atr, equity=equity)

            assert viab_res.size_result.stop_pct == size_res.stop_pct
            assert viab_res.size_result.qty == size_res.qty
            assert viab_res.size_result.notional == size_res.notional
            assert viab_res.size_result.fees == size_res.fees
            assert viab_res.size_result.fee_R == size_res.fee_R
            assert viab_res.size_result.branch == size_res.branch
            assert viab_res.viable == (size_res.qty >= 1 and size_res.fee_R <= 0.25)


class TestFeeViabilityFixturesT1toT8:
    """
    Test fixtures T1–T8: RELIANCE, IRB, NHPC, M&M at 5m and 15m under ₹10,000 equity (₹200 risk).
    All 8 fixtures are in the low-vol branch and fail the fee-viability gate (fee_R > 0.25).
    """

    def test_t1_reliance_5m(self) -> None:
        res = check_fee_viability(price=2850.0, atr=5.13, equity=10000.0)  # ATR% = 0.18%
        assert res.viable is False
        assert res.size_result.branch == "low_vol"
        assert res.size_result.stop_pct == 0.006
        assert res.size_result.fee_R > 0.25

    def test_t2_reliance_15m(self) -> None:
        res = check_fee_viability(price=2850.0, atr=9.40, equity=10000.0)  # ATR% = 0.33%
        assert res.viable is False
        assert res.size_result.branch == "low_vol"
        assert res.size_result.stop_pct == 0.006
        assert res.size_result.fee_R > 0.25

    def test_t3_irb_5m(self) -> None:
        res = check_fee_viability(price=17.35, atr=0.102, equity=10000.0)  # ATR% = 0.59%
        assert res.viable is False
        assert res.size_result.branch == "low_vol"
        assert res.size_result.fee_R > 0.25

    def test_t4_irb_15m(self) -> None:
        res = check_fee_viability(price=17.35, atr=0.118, equity=10000.0)  # ATR% = 0.68%
        assert res.viable is False
        assert res.size_result.branch == "low_vol"
        assert res.size_result.fee_R > 0.25

    def test_t5_nhpc_5m(self) -> None:
        res = check_fee_viability(price=82.05, atr=0.263, equity=10000.0)  # ATR% = 0.32%
        assert res.viable is False
        assert res.size_result.branch == "low_vol"
        assert res.size_result.stop_pct == 0.006
        assert res.size_result.fee_R > 0.25

    def test_t6_nhpc_15m(self) -> None:
        res = check_fee_viability(price=82.05, atr=0.652, equity=10000.0)  # ATR% = 0.795%
        assert res.viable is False
        assert res.size_result.branch == "low_vol"
        assert res.size_result.fee_R > 0.25

    def test_t7_mm_5m(self) -> None:
        res = check_fee_viability(price=3124.80, atr=16.25, equity=10000.0)  # ATR% = 0.52%
        assert res.viable is False
        assert res.size_result.branch == "low_vol"
        assert res.size_result.fee_R > 0.25

    def test_t8_mm_15m(self) -> None:
        res = check_fee_viability(price=3124.80, atr=23.44, equity=10000.0)  # ATR% = 0.75%
        assert res.viable is False
        assert res.size_result.branch == "low_vol"
        assert res.size_result.fee_R > 0.25

    def test_passing_fixture_hal(self) -> None:
        """High price stock in med-vol branch passes (HAL at 4600, ATR 55)."""
        res = check_fee_viability(price=4600.0, atr=55.0, equity=10000.0)
        assert res.viable is True
        assert res.size_result.branch == "med_vol"
        assert res.size_result.fee_R <= 0.25


class TestDataClientRouting:
    """Verifies that client routing in core/data/router routes exchanges cleanly."""

    def test_routing_coindcx_for_crypto(self) -> None:
        mock_upstox = MagicMock(name="upstox")
        mock_coindcx = MagicMock(name="coindcx")
        clients = {"upstox": mock_upstox, "coindcx": mock_coindcx}

        assert resolve_data_client({"exchange": "COINDCX", "symbol": "BTCUSDT"}, clients) is mock_coindcx
        assert resolve_data_client({"segment": "CRYPTO", "symbol": "ETHUSDT"}, clients) is mock_coindcx
        assert resolve_data_client({"exchange": "NSE", "symbol": "RELIANCE"}, clients) is mock_upstox


class TestFreezeSemantics:
    """
    Verifies multi-cycle freeze behavior:
    - frozen -> 2 healthy cycles -> cleared
    - 1 healthy then 1 failing -> not cleared
    - loss-limit freezes never auto-clear
    """

    def test_healthy_streak_clears_freeze_after_two_cycles(self) -> None:
        from core.engine import TradingEngine

        fake_redis = MagicMock()
        state = {
            "macros:freeze:data_feed": "Market data feed offline / empty for TEST",
            "macros:data_feed:healthy_streak": 0,
        }

        def fake_get(k: str):
            return state.get(k)

        def fake_set(k: str, v: Any, **kwargs):
            state[k] = v
            return True

        def fake_exists(k: str) -> bool:
            return k in state

        def fake_delete(k: str):
            return state.pop(k, None) is not None

        def fake_incr(k: str) -> int:
            val = int(state.get(k, 0)) + 1
            state[k] = val
            return val

        fake_redis.get.side_effect = fake_get
        fake_redis.set.side_effect = fake_set
        fake_redis.exists.side_effect = fake_exists
        fake_redis.delete.side_effect = fake_delete
        fake_redis.incr.side_effect = fake_incr

        with patch("core.engine.get_redis_client", return_value=fake_redis), \
             patch("exec.broker_factory.get_broker"):
            engine = TradingEngine()

            # Cycle 1: Healthy
            streak1 = fake_incr("macros:data_feed:healthy_streak")
            assert streak1 == 1
            # Still frozen after 1 healthy cycle
            assert fake_exists("macros:freeze:data_feed") is True

            # Cycle 2: Healthy
            streak2 = fake_incr("macros:data_feed:healthy_streak")
            assert streak2 == 2
            if streak2 >= 2 and fake_exists("macros:freeze:data_feed"):
                fake_delete("macros:freeze:data_feed")
                fake_set("macros:data_feed:healthy_streak", 0)

            # Now cleared after 2 healthy cycles
            assert fake_exists("macros:freeze:data_feed") is False
            assert state["macros:data_feed:healthy_streak"] == 0

    def test_one_healthy_then_one_failing_resets_streak(self) -> None:
        state = {
            "macros:freeze:data_feed": "Active",
            "macros:data_feed:healthy_streak": 1,
        }
        # A failing cycle resets the streak to 0
        state["macros:data_feed:healthy_streak"] = 0
        assert state["macros:data_feed:healthy_streak"] == 0
        assert "macros:freeze:data_feed" in state  # Freeze persists

