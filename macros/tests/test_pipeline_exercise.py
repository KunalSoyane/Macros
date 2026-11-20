"""
tests/test_pipeline_exercise.py — Paper Pipeline-Exercise Profile Verification.

DOCUMENTED PROFILE: 'pipeline-exercise'
PURPOSE:
  Purely functional integration verification of the complete trade execution pipeline in paper mode.
  Uses higher paper equity (₹500,000) and relaxed MAX_COST_R (0.80) to guarantee that candidate symbols
  clear the fee-viability gate, produce proposals, get cryptographically approved by RiskGuard,
  get filled in PaperBroker, get monitored for SL/TP breaches, and trigger forced auto-squareoff at 15:20 IST.

WARNING:
  This profile is STRICTLY for plumbing and operational health verification.
  IT IS NOT FOR PERFORMANCE EVALUATION OR STRATEGY ALPHA VALIDATION.
"""

from __future__ import annotations

import datetime
from unittest.mock import MagicMock, patch

import pytest

from config import settings
from core.analysis.indicators import DonchianBand, TechnicalSnapshot
from core.analysis.regime import RegimeSnapshot
from core.analysis.screener import check_fee_viability
from core.strategies.mean_reversion import MeanReversionStrategy
from exec.position_manager import PositionManager
from exec.verifier import verify_order_signature
from risk_guard.guard import RiskGuard


IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


class MockDateTime(datetime.datetime):
    _mock_now = None

    @classmethod
    def now(cls, tz=None):
        if cls._mock_now is not None:
            return cls._mock_now
        return super().now(tz)


def _make_snapshot(price: float = 2400.0, atr_val: float = 25.0) -> TechnicalSnapshot:
    """Create a realistic technical snapshot for an oversold large cap symbol (e.g. RELIANCE)."""
    return TechnicalSnapshot(
        symbol="RELIANCE",
        last_close=price,
        ema_9=2480.0,
        ema_21=2500.0,
        ema_50=2520.0,
        rsi_14=25.0,  # Oversold -> triggers MeanReversion
        atr_14=atr_val,
        atr_pct=atr_val / price * 100.0,
        vwap=2490.0,
        donchian=DonchianBand(upper=2550.0, lower=2450.0, mid=2500.0),
        adx_14=15.0,  # < adx_max (20.0) -> passes ADX gate
        daily_atr_pct=0.012,
        volume_ratio_20=1.2,
    )


def test_pipeline_exercise_complete_flow():
    """
    Exercise the full paper pipeline end-to-end under the pipeline-exercise profile:
    1. Fee-viability gate passes with exercise capital (₹500,000)
    2. Strategy generates proposal
    3. RiskGuard approves & cryptographically signs the order
    4. Order signature verified
    5. Position monitoring at 14:30 IST verifies position remains open
    6. 15:20 IST auto-squareoff closes the intraday position
    """
    # ── Step 1: Fee-viability under pipeline-exercise profile ──────────────────
    exercise_equity = 500000.0  # ₹500,000 capital
    relaxed_max_cost_r = 0.80   # Relaxed cost gate
    snapshot = _make_snapshot(price=2400.0, atr_val=25.0)

    viab = check_fee_viability(
        price=snapshot.last_close,
        atr=snapshot.atr_14,
        equity=exercise_equity,
        max_cost_r=relaxed_max_cost_r,
        fee_viability_k=1.0,
        product="equity_intraday",
    )
    assert viab.viable is True, f"Fee viability must pass in pipeline-exercise: {viab.size_result.branch}"
    assert viab.size_result.qty > 0

    # ── Step 2: Strategy Proposal Generation ─────────────────────────────────
    strat = MeanReversionStrategy()
    strat.equity = exercise_equity
    regime = RegimeSnapshot(
        ts=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        regime_label="CHOPPY_RANGE",
        volatility_regime="NORMAL_VOL",
        trend_regime="RANGING",
        metrics={},
        symbol="RELIANCE",
    )
    prop = strat.generate("RELIANCE", snapshot, regime)
    assert prop is not None, "MeanReversion should generate BUY proposal for oversold snapshot"
    assert prop.symbol == "RELIANCE"
    assert prop.side == "BUY"
    assert prop.sl < prop.entry_price < prop.tp

    # ── Step 3: RiskGuard Evaluation & Cryptographic Signing ─────────────────
    fake_redis = MagicMock()
    fake_redis.get.return_value = None  # No freeze / kill switch active
    with patch("risk_guard.guard.get_redis_client", return_value=fake_redis), \
         patch("risk_guard.killswitch.get_redis_client", return_value=fake_redis):
        guard = RiskGuard(redis_client=fake_redis)
        guard._db_available = False  # hermetic test

        payload = {
            "proposal": {
                "proposal_id": f"pipe_{prop.symbol}_001",
                "symbol": prop.symbol,
                "strategy": "mean_reversion",
                "side": prop.side,
                "qty": 50,
                "price": prop.entry_price,
                "sl": prop.sl,
                "tp": prop.tp,
                "product": "MIS",
                "segment": "EQUITY",
                "leverage": 5.0,
            },
            "current_equity": exercise_equity,
            "current_daily_pnl": 0.0,
            "current_open_positions": 0,
            "available_cash": exercise_equity,
        }
        time_1430 = datetime.datetime(2026, 11, 20, 14, 30, 0, tzinfo=IST)
        decision, signed_order = guard.process_proposal(
            proposal=payload["proposal"],
            current_equity=exercise_equity,
            current_daily_pnl=0.0,
            current_open_positions=0,
            available_cash=exercise_equity,
            current_time=time_1430,
        )

    assert decision.verdict in ("APPROVED", "SHRUNK")
    assert decision.approved_qty > 0
    assert signed_order is not None
    assert "signature" in signed_order

    # ── Step 4: Verification of Cryptographic Signature ──────────────────────
    signing_key = settings.RISK_SIGNING_KEY.get_secret_value()
    assert verify_order_signature(signed_order, key_hex=signing_key) is True

    # ── Step 5: Position Monitoring at 14:30 IST ─────────────────────────────
    mock_redis = MagicMock()
    mock_redis.get.return_value = None
    mock_broker = MagicMock()

    pm = PositionManager(redis_client=mock_redis, broker=mock_broker)
    pm.get_market_data = MagicMock(return_value=(prop.entry_price, prop.entry_price + 5.0, prop.entry_price - 5.0, 1000.0, False))
    pm.execute_with_retry = MagicMock(return_value=(True, "ORDER_EXECUTED", prop.entry_price))

    mock_pos = MagicMock()
    mock_pos.id = 101
    mock_pos.symbol = "RELIANCE"
    mock_pos.product = "MIS"
    mock_pos.segment = "EQUITY"
    mock_pos.side = "LONG"
    mock_pos.qty = signed_order["qty"]
    mock_pos.leverage = 1.0
    mock_pos.avg_entry_price = prop.entry_price
    mock_pos.current_price = prop.entry_price
    mock_pos.sl_price = signed_order["sl"]
    mock_pos.tp_price = signed_order["tp"]
    mock_pos.liquidation_price = None
    mock_pos.margin_used = 0.0
    mock_pos.is_open = True
    mock_pos.updated_at = datetime.datetime(2026, 11, 20, 14, 30, 0, tzinfo=IST)

    # At 14:30 IST -> Monitored, within bounds, no exit triggered
    now_1430 = datetime.datetime(2026, 11, 20, 14, 30, 0, tzinfo=IST)
    MockDateTime._mock_now = now_1430
    with patch("exec.position_manager.datetime", MockDateTime), \
         patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.os.path.exists", return_value=False):
        mock_session = MagicMock()
        mock_session.scalars.return_value.all.return_value = [mock_pos]
        mock_session.get.return_value = mock_pos
        mock_db.return_value.__enter__.return_value = mock_session

        pm.scan_open_positions()
        mock_broker.execute_order.assert_not_called()
        pm.execute_with_retry.assert_not_called()

    # ── Step 6: 15:20 IST Forced Auto-Squareoff ──────────────────────────────
    now_1520 = datetime.datetime(2026, 11, 20, 15, 20, 0, tzinfo=IST)
    MockDateTime._mock_now = now_1520
    with patch("exec.position_manager.datetime", MockDateTime), \
         patch("exec.position_manager.get_db_session") as mock_db, \
         patch("exec.position_manager.os.path.exists", return_value=False):
        mock_session = MagicMock()
        mock_session.scalars.return_value.all.return_value = [mock_pos]
        mock_session.get.return_value = mock_pos
        mock_db.return_value.__enter__.return_value = mock_session

        pm.scan_open_positions()
        # Verify execute_with_retry was called for forced square-off
        pm.execute_with_retry.assert_called_once()
        call_kwargs = pm.execute_with_retry.call_args.kwargs
        assert call_kwargs.get("position_id") == mock_pos.id, (
            f"Expected position_id={mock_pos.id}, got call_args={pm.execute_with_retry.call_args}"
        )
        assert "AUTO-SQUARE-OFF" in call_kwargs.get("reason", ""), (
            f"Expected reason containing 'AUTO-SQUARE-OFF', got {call_kwargs.get('reason')!r}"
        )
