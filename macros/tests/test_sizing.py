"""
tests/test_sizing.py — Unit tests for Wilson-Kelly sizing, notional caps, and cost-aware sizing.
"""

from __future__ import annotations

import math
import pytest

from core.strategies.sizing import (
    calculate_kelly_fraction,
    calculate_risk_budget,
    size_proposal,
    wilson_score_lower_bound,
)
from exec.fees import calculate_round_trip_fees


class TestWilsonScoreInterval:
    def test_empty_or_zero_trials(self) -> None:
        assert wilson_score_lower_bound(0, 0) == 0.0
        assert wilson_score_lower_bound(5, -1) == 0.0

    def test_lower_bound_bounds(self) -> None:
        for total in [1, 10, 50, 100]:
            for wins in range(0, total + 1):
                lb = wilson_score_lower_bound(wins, total)
                assert 0.0 <= lb <= 1.0
                assert lb <= (wins / total) + 1e-6

    def test_known_value_30_of_50(self) -> None:
        # 30 wins in 50 trials (60% win rate), 95% Wilson lower bound is ~0.4618
        lb = wilson_score_lower_bound(30, 50, z=1.95996)
        assert pytest.approx(0.4618, abs=0.005) == lb

    def test_monotonicity(self) -> None:
        # Increasing wins with fixed total increases lower bound
        lb1 = wilson_score_lower_bound(20, 50)
        lb2 = wilson_score_lower_bound(30, 50)
        lb3 = wilson_score_lower_bound(40, 50)
        assert lb1 < lb2 < lb3

        # Increasing total with same 50% win rate narrows interval (raises lower bound)
        lb_small = wilson_score_lower_bound(10, 20)
        lb_large = wilson_score_lower_bound(100, 200)
        assert lb_small < lb_large


class TestKellyFraction:
    def test_breakeven_yields_zero_kelly(self) -> None:
        # RR=2.0, c=0.25 -> b = 1.75/1.25 = 1.4
        # Breakeven p* = (1 + c)/(1 + RR) = 1.25 / 3 = 0.416666...
        p_star = 1.25 / 3.0
        f = calculate_kelly_fraction(p_star, rr=2.0, c=0.25)
        assert pytest.approx(0.0, abs=1e-6) == f

    def test_sub_breakeven_yields_zero(self) -> None:
        # Win rate 35% < 41.67% breakeven -> f must be clamped to 0.0
        f = calculate_kelly_fraction(0.35, rr=2.0, c=0.25)
        assert f == 0.0

    def test_positive_edge_kelly(self) -> None:
        # RR=2.0, c=0.25 -> b = 1.4. For p=0.50:
        # f = 0.50 - (0.50 / 1.4) = 0.50 - 0.35714 = 0.142857
        f = calculate_kelly_fraction(0.50, rr=2.0, c=0.25)
        expected = 0.50 - (0.50 / 1.4)
        assert pytest.approx(expected, rel=1e-4) == f


class TestRiskBudgetCalculation:
    def test_under_20_trades_uses_prior(self) -> None:
        # Under 20 trades: prior p = 0.40, r = 1% of equity
        equity = 3000.0
        r, p, f = calculate_risk_budget(equity, trade_history_total=0)
        assert p == 0.40
        assert pytest.approx(30.0) == r  # 1% of 3000

        r19, p19, _ = calculate_risk_budget(equity, trade_history_wins=15, trade_history_total=19)
        assert p19 == 0.40
        assert pytest.approx(30.0) == r19

    def test_at_or_above_20_trades_uses_wilson_kelly(self) -> None:
        equity = 10000.0
        # 30 wins in 50 -> Wilson lower bound ~ 0.4618
        # b = 1.4 -> Kelly f ~ 0.0774 -> Quarter-Kelly ~ 0.01935 (1.935%)
        # Capped by MAX_RISK_PER_TRADE_PCT = 2.0% -> min(0.02, 0.01935) = 0.01935
        # r = 10000 * 0.01935 = 193.5
        r, p, f = calculate_risk_budget(
            equity,
            max_risk_pct=2.0,
            trade_history_wins=30,
            trade_history_total=50,
            rr=2.0,
            cost_r=0.25,
        )
        assert p > 0.45
        assert f > 0.07
        assert pytest.approx(193.5, abs=5.0) == r

    def test_negative_edge_yields_zero_budget(self) -> None:
        equity = 10000.0
        # 10 wins in 50 (20% win rate) -> negative edge -> r = 0.0
        r, p, f = calculate_risk_budget(
            equity,
            max_risk_pct=2.0,
            trade_history_wins=10,
            trade_history_total=50,
            rr=2.0,
            cost_r=0.25,
        )
        assert r == 0.0
        assert f == 0.0


class TestSizingProposal:
    def test_worked_example_from_prompt(self) -> None:
        """
        Worked example from prompt:
        price 500, stop 1.1% (5.5), r = 30 -> qty 5, notional 2,500, cost ~6.81 ~ 0.25R.
        """
        price = 500.0
        stop_dist = 5.5  # 1.1% of 500
        sl = price - stop_dist  # 494.5
        r = 30.0

        # Method A: passing explicit risk_inr=30.0
        res_a = size_proposal(
            side="BUY",
            entry_price=price,
            sl=sl,
            equity=3000.0,
            risk_inr=r,
            product="equity_intraday",
        )
        assert res_a.requested_qty == 5
        assert res_a.notional == 2500.0
        assert res_a.risk_per_share == 5.5
        assert res_a.risk_inr == 27.5
        assert res_a.rejection_reason is None

        # Method B: equity=3000, under 20 trades (total=10) -> r = 1% of 3000 = 30.0
        res_b = size_proposal(
            side="BUY",
            entry_price=price,
            sl=sl,
            equity=3000.0,
            trade_history_total=10,
            product="equity_intraday",
        )
        assert res_b.requested_qty == 5
        assert res_b.notional == 2500.0
        assert res_b.risk_inr == 27.5

        # Check fees for round trip 2,500 buy & 2,500 sell (B1 Upstox MIS 0.06% + 0.00307% exch)
        fee_result = calculate_round_trip_fees(res_a.notional, res_a.notional, "equity_intraday")
        total_fee = fee_result.total_fee
        assert pytest.approx(4.43, abs=0.02) == total_fee
        cost_in_r = total_fee / res_a.risk_inr
        assert pytest.approx(0.161, abs=0.01) == cost_in_r

    def test_product_notional_caps(self) -> None:
        equity = 1000.0
        price = 200.0
        sl = 198.0  # risk per share = 2.0
        # By risk: if risk budget = 50 INR -> max_qty_by_risk = 25 shares (notional = 5000)

        # 1. equity_intraday with leverage=5.0: cap = 1000 * 5 = 5000 -> qty 25
        res_intra = size_proposal(
            side="BUY",
            entry_price=price,
            sl=sl,
            equity=equity,
            risk_inr=50.0,
            max_leverage=5.0,
            product="equity_intraday",
        )
        assert res_intra.requested_qty == 25
        assert res_intra.notional == 5000.0

        # 2. equity_delivery: cap = 1000 * 1.0 = 1000 -> max_qty = 1000 / 200 = 5 shares
        res_deliv = size_proposal(
            side="BUY",
            entry_price=price,
            sl=sl,
            equity=equity,
            risk_inr=50.0,
            max_leverage=5.0,
            product="equity_delivery",
        )
        assert res_deliv.requested_qty == 5
        assert res_deliv.notional == 1000.0

        # 3. crypto with crypto_max_leverage=3.0: cap = 1000 * min(5, 3) = 3000 -> max_qty = 15 shares
        res_crypto = size_proposal(
            side="BUY",
            entry_price=price,
            sl=sl,
            equity=equity,
            risk_inr=50.0,
            max_leverage=5.0,
            crypto_max_leverage=3.0,
            product="crypto",
        )
        assert res_crypto.requested_qty == 15
        assert res_crypto.notional == 3000.0

    def test_size_below_min_rejections(self) -> None:
        # A: not enough risk budget for 1 share
        res_zero = size_proposal(
            side="BUY",
            entry_price=1000.0,
            sl=900.0,  # risk = 100
            equity=100.0,
            risk_inr=5.0,  # risk budget 5 < 100
            lot_size=1,
        )
        assert res_zero.requested_qty == 0
        assert res_zero.rejection_reason == "size_below_min"

        # B: lot_size = 10, but risk allows only 8
        res_lot = size_proposal(
            side="BUY",
            entry_price=100.0,
            sl=90.0,  # risk = 10
            equity=1000.0,
            risk_inr=80.0,  # allows 8 shares
            lot_size=10,
        )
        assert res_lot.requested_qty == 0
        assert res_lot.rejection_reason == "size_below_min"

        # C: crypto below min_crypto_lot
        res_crypto_min = size_proposal(
            side="BUY",
            entry_price=100.0,
            sl=90.0,
            equity=1000.0,
            risk_inr=50.0,  # allows 5
            product="crypto",
            min_crypto_lot=10.0,
        )
        assert res_crypto_min.requested_qty == 0
        assert res_crypto_min.rejection_reason == "size_below_min"

        # D: negative edge under Wilson-Kelly -> r = 0 -> size_below_min
        res_neg_edge = size_proposal(
            side="BUY",
            entry_price=500.0,
            sl=494.5,
            equity=5000.0,
            trade_history_wins=5,
            trade_history_total=50,
        )
        assert res_neg_edge.requested_qty == 0
        assert res_neg_edge.rejection_reason == "size_below_min"

    def test_backwards_compatibility_without_trade_history(self) -> None:
        # When trade_history is None and risk_inr is None:
        # r = equity * max_risk_pct / 100
        # equity=1000, max_risk_pct=2.0 -> r = 20. risk_per_share = |100-97| = 3 -> 6 shares -> lot_size=5 -> 5
        res = size_proposal(
            side="BUY",
            entry_price=100.0,
            sl=97.0,
            equity=1000.0,
            max_risk_pct=2.0,
            lot_size=5,
        )
        assert res.requested_qty == 5
        assert res.rejection_reason is None

    def test_loss_reduces_sized_qty(self) -> None:
        """Item 7: Test that an accumulated loss (reduced equity) reduces the sized qty."""
        entry = 2429.20
        sl = 2410.00
        # 1. Base capital = 10,000 INR
        base_res = size_proposal(
            side="BUY",
            entry_price=entry,
            sl=sl,
            equity=10000.0,
            max_risk_pct=2.0,
            product="equity_intraday",
        )
        assert base_res.requested_qty > 0

        # 2. Capital after 1,500 INR loss = 8,500 INR
        loss_res = size_proposal(
            side="BUY",
            entry_price=entry,
            sl=sl,
            equity=8500.0,
            max_risk_pct=2.0,
            product="equity_intraday",
        )
        assert loss_res.requested_qty > 0
        assert loss_res.requested_qty < base_res.requested_qty
        assert loss_res.risk_inr < base_res.risk_inr
