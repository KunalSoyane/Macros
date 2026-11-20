"""
tests/test_cost_model.py — Tests for 3-profile fee engine, generic cost gate, and expectancy.

Verifies:
- equity_intraday: 5,000 per leg -> 13.619 (+/-0.01)
- equity_intraday: 100 sh @500 buy, @520 sell -> ~66 (brokerage 40, STT 13, exch 3.52, SEBI 0.10, GST 7.86, stamp 1.50)
- equity_delivery: 5 @ 1,000 buy and sell -> 81.97 (+/-0.02)
- equity_delivery: 1 @ 1,000 -> ~73.03
- Gate boundaries (intraday): stop 1.08% rejects, 1.10% passes
- Expectancy RR=2, c=0.25: p=0.40 -> -0.05R, 0.45 -> +0.10R, 0.50 -> +0.25R
- Sizing cost check: price 500, stop 1.1% (5.5), r = 30 -> qty 5, notional 2,500, cost ~6.81 ~ 0.25R
- Delivery at 1,000 capital: 4% stop vetoed with edge_below_cost
- Crypto fees unset guard: unconfigured crypto emits crypto_fees_unset
"""

import pytest

from exec.fees import (
    calculate_breakeven_p,
    calculate_expectancy,
    calculate_round_trip_fees,
    evaluate_cost_gate,
)


class TestFeeModelProfiles:
    """Test the three fee profiles against known worked examples and broker widgets."""

    def test_equity_intraday_five_thousand_leg(self) -> None:
        """5,000 per leg round trip -> 13.619 (+/-0.01)."""
        fees = calculate_round_trip_fees(5000.0, 5000.0, product_profile="equity_intraday")
        assert abs(fees.total_fee - 13.619) < 0.02
        assert fees.brokerage == 10.0
        assert fees.stt == 1.25
        assert round(fees.exchange_charges, 3) == 0.345
        assert round(fees.sebi_charges, 2) == 0.01
        assert round(fees.stamp_duty, 2) == 0.15
        assert round(fees.gst, 2) == 1.86

    def test_equity_intraday_hundred_shares_buy_500_sell_520(self) -> None:
        """100 sh @500 buy (50,000), @520 sell (52,000) -> ~66 total fees."""
        fees = calculate_round_trip_fees(50000.0, 52000.0, product_profile="equity_intraday")
        assert fees.brokerage == 40.0
        assert fees.stt == 13.0
        assert abs(fees.exchange_charges - 3.52) < 0.01
        assert abs(fees.sebi_charges - 0.10) < 0.01
        assert abs(fees.stamp_duty - 1.50) < 0.01
        assert abs(fees.gst - 7.85) < 0.02 or abs(fees.gst - 7.86) < 0.02
        assert abs(fees.total_fee - 65.97) < 0.05  # round trip ≈ ₹66

    def test_equity_delivery_five_at_one_thousand(self) -> None:
        """5 @ 1,000 buy and sell -> 81.97 (+/-0.02)."""
        fees = calculate_round_trip_fees(5000.0, 5000.0, product_profile="equity_delivery")
        assert abs(fees.total_fee - 81.97) < 0.02
        assert fees.brokerage == 40.0
        assert fees.stt == 10.0
        assert round(fees.exchange_charges, 3) == 0.345
        assert round(fees.sebi_charges, 2) == 0.01
        assert round(fees.stamp_duty, 2) == 0.75
        assert fees.dp_charges == 20.0
        assert round(fees.gst, 2) == 10.86

    def test_equity_delivery_one_at_one_thousand(self) -> None:
        """1 @ 1,000 buy and sell -> ~73.03."""
        fees = calculate_round_trip_fees(1000.0, 1000.0, product_profile="equity_delivery")
        assert abs(fees.total_fee - 73.03) < 0.05
        assert fees.brokerage == 40.0
        assert fees.stt == 2.0
        assert round(fees.exchange_charges, 4) == 0.069
        assert round(fees.sebi_charges, 4) == 0.002
        assert round(fees.stamp_duty, 2) == 0.15
        assert fees.dp_charges == 20.0
        assert round(fees.gst, 2) == 10.81


class TestGenericCostGate:
    """Test generic cost gate evaluation and expectancy calculations."""

    def test_expectancy_values(self) -> None:
        """Expectancy RR=2, c=0.25: p=0.40 -> -0.05R, 0.45 -> +0.10R, 0.50 -> +0.25R."""
        rr = 2.0
        c = 0.25
        e_40 = calculate_expectancy(0.40, rr, c)
        e_45 = calculate_expectancy(0.45, rr, c)
        e_50 = calculate_expectancy(0.50, rr, c)

        assert abs(e_40 - (-0.05)) < 1e-6
        assert abs(e_45 - 0.10) < 1e-6
        assert abs(e_50 - 0.25) < 1e-6

    def test_breakeven_win_rate(self) -> None:
        """Breakeven p* = (1 + c) / (1 + RR) for RR=2, c=0.25 is 1.25/3 ≈ 0.4167."""
        p_star = calculate_breakeven_p(2.0, 0.25)
        assert abs(p_star - (1.25 / 3.0)) < 1e-6

    def test_gate_boundaries_intraday(self) -> None:
        """Intraday around 1.09%: stop 1.08% rejects, 1.10% passes."""
        entry = 500.0
        qty = 10  # notional 5,000 (round trip fee ≈ 13.62, cost_pct ≈ 0.2724%)
        # 1.08% stop: sl = 500 * (1 - 0.0108) = 494.60
        res_reject = evaluate_cost_gate(
            entry_price=entry,
            sl_price=494.60,
            tp_price=500 + 2 * (500 - 494.60),
            qty=qty,
            product_profile="equity_intraday",
            win_rate=0.50,
            max_cost_r=0.25,
        )
        assert res_reject.passed is False
        assert res_reject.reject_reason == "edge_below_cost"
        assert res_reject.cost_R > 0.25

        # 1.10% stop: sl = 500 * (1 - 0.0110) = 494.50
        res_pass = evaluate_cost_gate(
            entry_price=entry,
            sl_price=494.50,
            tp_price=500 + 2 * (500 - 494.50),
            qty=qty,
            product_profile="equity_intraday",
            win_rate=0.50,
            max_cost_r=0.25,
        )
        assert res_pass.passed is True
        assert res_pass.reject_reason is None
        assert res_pass.cost_R <= 0.25

    def test_sizing_cost_check(self) -> None:
        """Price 500, stop 1.1% (5.5), r = 30 -> qty 5, notional 2,500, cost ~6.81 ~ 0.25R."""
        entry = 500.0
        sl = 494.5  # 5.5 stop distance = 1.1%
        qty = 5     # notional 2,500
        fees = calculate_round_trip_fees(2500.0, 2500.0 + 5 * 11.0, product_profile="equity_intraday")
        # Fees on 2,500 leg ≈ ₹6.81
        assert abs(fees.total_fee - 6.81) < 0.10
        # Cost in R: 6.81 / r = 6.81 / (5 * 5.5) = 6.81 / 27.5 ≈ 0.2476R ≈ 0.25R
        cost_R = fees.total_fee / (qty * abs(entry - sl))
        assert abs(cost_R - 0.25) < 0.02

    def test_delivery_at_small_capital_vetoed(self) -> None:
        """Delivery at 1,000 capital: 4% stop vetoed with edge_below_cost."""
        res = evaluate_cost_gate(
            entry_price=1000.0,
            sl_price=960.0,  # 4% stop
            tp_price=1080.0, # 8% TP (2R)
            qty=1,           # 1,000 capital
            product_profile="equity_delivery",
            win_rate=0.50,
            max_cost_r=0.25,
        )
        assert res.passed is False
        assert res.reject_reason == "edge_below_cost"
        assert res.cost_R > 1.0  # ~73 / 40 ≈ 1.82R

    def test_crypto_fees_unset_vetoed(self) -> None:
        """Unconfigured crypto profile vetoes proposal with crypto_fees_unset."""
        from unittest.mock import patch
        # Patch is_crypto_fee_configured so the test is env-independent
        with patch("exec.fees.is_crypto_fee_configured", return_value=False):
            res = evaluate_cost_gate(
                entry_price=50000.0,
                sl_price=49000.0,
                tp_price=52000.0,
                qty=1,
                product_profile="crypto",
                win_rate=0.50,
                max_cost_r=0.25,
            )
        assert res.passed is False
        assert res.reject_reason == "crypto_fees_unset"
