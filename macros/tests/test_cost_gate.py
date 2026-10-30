"""
tests/test_cost_gate.py — P4: Cost gate before LLM and sizing, slippage in risk/unit.

Verifies:
  1. SOL: BUY 54 @ 182.39, fee 0.2%/leg + slippage 0.05%/leg, SL 181.07
     -> cost_R ~ 0.69 > MAX_COST_R (0.25) -> vetoed with reject_reason="edge_below_cost".
  2. If crypto fee parameters are unset (None) -> reject_reason="crypto_fees_unset".
  3. Slippage is included in risk_per_unit in shrink_proposal_size:
     risk_per_unit = |price - sl| + slippage_per_unit.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from exec.fees import evaluate_cost_gate
from risk_guard.shrink import shrink_proposal_size


def test_sol_cost_gate_vetoed_edge_below_cost() -> None:
    """SOLUSDT with tight stop (0.72%) vs 0.50% round trip costs results in cost_R ~0.69."""
    mock_settings = MagicMock()
    mock_settings.COINDCX_TAKER_FEE_PCT = 0.20
    mock_settings.COINDCX_MAKER_FEE_PCT = 0.20
    mock_settings.COINDCX_GST_PCT = 18.0
    mock_settings.COINDCX_TDS_PCT = 1.0
    mock_settings.COINDCX_SLIPPAGE_PCT = 0.05
    mock_settings.MAX_COST_R = 0.25

    with patch("exec.fees.settings", mock_settings):
        res = evaluate_cost_gate(
            entry_price=182.39,
            sl_price=181.07,
            tp_price=185.01,
            qty=54,
            product_profile="crypto",
            win_rate=0.50,
            max_cost_r=0.25,
        )
        assert res.passed is False
        assert res.reject_reason == "edge_below_cost"
        # cost_R = cost_pct / stop_pct; with TDS=1% on sell leg,
        # cost_pct ~ 1.47%, stop_pct ~ 0.72% -> cost_R ~ 2.03 > 0.25
        assert res.cost_R > 0.25


def test_crypto_fees_unset_rejection() -> None:
    """When CoinDCX fees are None, evaluate_cost_gate returns reject_reason='crypto_fees_unset'."""
    mock_settings = MagicMock()
    mock_settings.COINDCX_TAKER_FEE_PCT = None

    with patch("exec.fees.settings", mock_settings):
        res = evaluate_cost_gate(
            entry_price=182.39,
            sl_price=181.07,
            tp_price=185.01,
            qty=54,
            product_profile="crypto",
        )
        assert res.passed is False
        assert res.reject_reason == "crypto_fees_unset"


def test_shrink_includes_slippage_in_risk_per_unit() -> None:
    """
    Price 182.39, SL 181.07 (|price - sl| = 1.32).
    Slippage 0.05% of 182.39 = ~0.0912.
    risk_per_unit should be ~ 1.4112, NOT 1.32.
    With available_capital = 50,000, leverage=1.0:
    - max_qty_by_capital = 50000 // 182.39 = 274.
    - without slippage: max_qty_by_risk = 200 // 1.32 = 151.
    - with slippage: max_qty_by_risk = 200 // 1.4112 = 141.
    """
    slippage_pct = 0.05
    verdict_without, qty_without, _ = shrink_proposal_size(
        requested_qty=200,
        price=182.39,
        sl=181.07,
        max_risk_amount=200.0,
        available_capital=50000.0,
        slippage_pct=0.0,
    )

    verdict_with, qty_with, _ = shrink_proposal_size(
        requested_qty=200,
        price=182.39,
        sl=181.07,
        max_risk_amount=200.0,
        available_capital=50000.0,
        slippage_pct=slippage_pct,
    )

    assert qty_without == 151
    assert qty_with == 141
    assert qty_with < qty_without
