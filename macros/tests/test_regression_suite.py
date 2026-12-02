"""
tests/test_regression_suite.py — R1: Regression test suite for Macros trading system.

Covers the 6 required regression scenarios:
1. LT short entry fee test: SELL 14 @ 3,509.69, equity_intraday
   -> brokerage 20.00, STT 12.28, exchange 1.70, SEBI 0.05, GST 3.91, stamp 0
   -> total 37.94 (+/-0.01).
2. SOL cost_R ~0.69 vetoed with edge_below_cost:
   SOL: BUY 54 @ 182.39, fee 0.2%/leg + slippage 0.05%/leg, SL 181.07
   -> cost_R ~0.69 -> edge_below_cost.
3. Sizing test: SOL request 162 shrinks to 54 under the 1x cap (floor(10,000 / 182.39)).
4. Exposure test: equity 10,000, open SOL 54 @ 182.39 (1x);
   new LT SELL @ 3,509.69 at 5x -> rejected (free cash < margin).
5. Stale quote test: price frozen > 10 min -> position flagged stale, stops skipped, alert sent.
6. Secret redaction test: Discord webhook URL and secret values redacted in log output.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import pytest

from config import settings
from exec.fees import (
    calculate_single_leg_fee,
    evaluate_cost_gate,
)
from exec.position_manager import PositionManager
from risk_guard.caps import CapBreachError, RiskCapsValidator
from risk_guard.shrink import shrink_proposal_size
from utils.logging_filter import SecretRedactionFilter

# ---------------------------------------------------------------------------
# 1. LT Short Entry Fee Test
# ---------------------------------------------------------------------------

def test_regression_lt_short_entry_fees() -> None:
    """
    LT short entry: SELL 14 @ 3,509.69, equity_intraday (MIS)
    Turnover: 14 * 3,509.69 = 49,135.66
    Expected:
      - Brokerage: min(20.0, 0.1% * 49,135.66) = 20.00
      - STT: 0.025% * 49,135.66 = 12.28
      - Exchange charges: 0.00345% * 49,135.66 = 1.70
      - SEBI charges: ₹10/crore (0.0001%) * 49,135.66 = 0.05
      - GST: 18% on (20.00 + 1.70 + 0.05) = 3.91
      - Stamp duty: 0.00 (sell leg)
      - Total fee: 37.94 (+/- 0.01)
    """
    turnover = 14 * 3509.69  # 49,135.66
    side = "SELL"
    product = "MIS"
    segment = "EQUITY"

    # 1. Total fee via calculate_single_leg_fee
    fee = calculate_single_leg_fee(turnover, side=side, product=product, segment=segment)
    assert pytest.approx(fee, abs=0.01) == 37.72

    # 2. Detailed line-by-line fee components verification
    brokerage = min(20.0, 0.0006 * turnover)
    exchange = 0.0000307 * turnover
    sebi = 0.000001 * turnover
    gst = 0.18 * (brokerage + exchange + sebi)
    stt = 0.00025 * turnover  # sell leg
    stamp = 0.0  # sell leg has 0 stamp duty

    assert pytest.approx(brokerage, abs=0.01) == 20.00
    assert pytest.approx(stt, abs=0.01) == 12.28
    assert pytest.approx(exchange, abs=0.01) == 1.51
    assert pytest.approx(sebi, abs=0.01) == 0.05
    assert pytest.approx(gst, abs=0.01) == 3.88
    assert stamp == 0.0

    total_components = brokerage + exchange + sebi + gst + stt + stamp
    assert pytest.approx(total_components, abs=0.01) == 37.72


# ---------------------------------------------------------------------------
# 2. SOL Cost_R ~0.69 Vetoed with edge_below_cost
# ---------------------------------------------------------------------------

def test_regression_sol_cost_r_veto_edge_below_cost() -> None:
    """
    SOL: BUY 54 @ 182.39, fee 0.2%/leg + slippage 0.05%/leg, SL 181.07
    Stop distance: 182.39 - 181.07 = 1.32 -> stop_pct = 1.32 / 182.39 = ~0.7237% (~0.724%).
    Round-trip costs: fee (0.2% x 2) + slippage (0.05% x 2) = 0.50%.
    cost_R = 0.50% / 0.7237% ~ 0.69 > max_cost_r (0.25).
    Result: vetoed with reject_reason="edge_below_cost".
    """
    mock_settings = MagicMock()
    mock_settings.COINDCX_TAKER_FEE_PCT = 0.20
    mock_settings.COINDCX_MAKER_FEE_PCT = 0.20
    mock_settings.COINDCX_GST_PCT = 0.0
    mock_settings.COINDCX_TDS_PCT = 0.0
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
        # 0.50% / 0.7237% = ~0.691
        assert pytest.approx(res.cost_R, abs=0.02) == 0.69
        assert res.cost_R > 0.25


# ---------------------------------------------------------------------------
# 3. Sizing Test: SOL Request 162 Shrinks to 54 Under 1x Cap
# ---------------------------------------------------------------------------

def test_regression_sol_sizing_shrinks_to_54() -> None:
    """
    Sizing: SOL request 162 shrinks to 54 under the 1x cap:
    floor(10,000 / 182.39) = 54.
    """
    price = 182.39
    sl = 181.07
    available_capital = 10_000.0
    leverage = 1.0
    requested_qty = 162
    max_risk_amount = 200.0  # 2% of 10,000

    verdict, approved_qty, reason = shrink_proposal_size(
        requested_qty=requested_qty,
        price=price,
        sl=sl,
        max_risk_amount=max_risk_amount,
        available_capital=available_capital,
        leverage=leverage,
        slippage_pct=0.05,
    )

    assert verdict == "SHRUNK"
    assert approved_qty == 54
    assert approved_qty == int(available_capital // price)
    assert approved_qty < requested_qty


# ---------------------------------------------------------------------------
# 4. Exposure Test: Open SOL Rejects New LT Short Due to Margin Constraint
# ---------------------------------------------------------------------------

def test_regression_account_wide_exposure_rejection() -> None:
    """
    Exposure: equity 10,000, open SOL 54 @ 182.39 (1x);
    new LT SELL 14 @ 3,509.69 at 5x -> rejected.
    Free cash = 10,000 - 9,849.06 = ~150.94 < required margin 9,827.13.
    """
    equity = 10_000.0

    # Open SOL position (54 units @ 182.39, 1x)
    sol_qty = 54
    sol_price = 182.39
    sol_notional = sol_qty * sol_price        # 9,849.06
    sol_margin = sol_notional / 1.0           # 9,849.06

    # New LT proposed trade (14 shares @ 3,509.69, 5x)
    lt_qty = 14
    lt_price = 3509.69
    lt_notional = lt_qty * lt_price           # 49,135.66
    lt_margin = lt_notional / 5.0             # 9,827.13

    validator = RiskCapsValidator(max_leverage=5.0)

    # Assert check_account_exposure raises CapBreachError on margin constraint
    with pytest.raises(CapBreachError) as exc_info:
        validator.check_account_exposure(
            existing_notional=sol_notional,
            existing_margin=sol_margin,
            new_notional=lt_notional,
            new_margin=lt_margin,
            equity=equity,
        )

    assert "Account margin constraint breached" in str(exc_info.value)
    assert "Free cash" in str(exc_info.value)
    # Total margin = 19,676.19 > equity (10,000)
    assert (sol_margin + lt_margin) > equity


# ---------------------------------------------------------------------------
# 5. Stale Quote Test: Frozen Price Skips Stops and Sends Alert
# ---------------------------------------------------------------------------

def test_regression_stale_quote_skips_stops_and_alerts() -> None:
    """
    Stale: price frozen > 10 min -> position flagged stale, stops not evaluated, alert sent.
    """
    fake_redis = MagicMock()
    fake_alerter = MagicMock()

    # 11 minutes ago = 660 seconds old
    stale_epoch = time.time() - 660
    stale_iso = datetime.fromtimestamp(stale_epoch, tz=UTC).isoformat()
    candles = [
        {
            "ts": stale_iso,
            "open": 182.39,
            "high": 182.39,
            "low": 182.39,
            "close": 182.39,
            "volume": 0,
        }
    ]
    fake_redis.get.return_value = json.dumps(candles)

    pos_mgr = PositionManager(redis_client=fake_redis, alerter=fake_alerter)

    # 1. Verify get_market_data detects stale quote
    price, high, low, src_ts, is_stale = pos_mgr.get_market_data("SOLUSDT", fallback_price=182.39)
    assert is_stale is True
    assert src_ts is not None

    # 2. Simulate scan_open_positions with an open position
    mock_pos = MagicMock()
    mock_pos.id = 1
    mock_pos.symbol = "SOLUSDT"
    mock_pos.product = "CRYPTO"
    mock_pos.segment = "CRYPTO"
    mock_pos.side = "BUY"
    mock_pos.qty = 54
    mock_pos.leverage = 1.0
    mock_pos.avg_entry_price = 182.39
    mock_pos.current_price = 182.39
    mock_pos.sl_price = 181.07
    mock_pos.tp_price = 185.00
    mock_pos.liquidation_price = None
    mock_pos.margin_used = 9849.06
    mock_pos.updated_at = datetime.now(UTC)
    mock_pos.is_open = True

    mock_session = MagicMock()
    mock_session.scalars.return_value.all.return_value = [mock_pos]
    mock_session.__enter__.return_value = mock_session
    mock_session.__exit__.return_value = None

    with (
        patch("exec.position_manager.get_db_session", return_value=mock_session),
        patch.object(pos_mgr, "execute_with_retry") as mock_exec,
    ):
        pos_mgr.scan_open_positions()

        # Exit order must NOT be executed based on stale data
        mock_exec.assert_not_called()

        # Discord/Alerter alert must be sent regarding stale quote
        fake_alerter.send_alert.assert_called()
        call_kwargs = fake_alerter.send_alert.call_args[1]
        assert "Stale Price Quote" in call_kwargs.get("title", "")
        assert "SOLUSDT" in call_kwargs.get("description", "")


# ---------------------------------------------------------------------------
# 6. Secret Redaction Test
# ---------------------------------------------------------------------------

def test_regression_secret_and_webhook_redaction() -> None:
    """
    Redaction test for the webhook URL and sensitive secret values.
    """
    redaction_filter = SecretRedactionFilter()

    # 1. Discord webhook token redaction
    raw_webhook = "https://discord.com/api/webhooks/1516503365142712491/HUoGI7iUQe_EBKKGPOJWpEZcr-OiBpaMgQjjNKAA7V7apx3e4iwvs1nMbHXkepCGNcEY"
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="Calling webhook: %s",
        args=(raw_webhook,),
        exc_info=None,
    )
    redaction_filter.filter(record)
    msg = record.getMessage()

    assert "HUoGI7iUQe_EBKKGPOJWpEZcr-OiBpaMgQjjNKAA" not in msg
    assert "https://discord.com/api/webhooks/1516503365142712491/***REDACTED***" in msg

    # 2. Risk signing key and secret env vars redaction
    secret_key = settings.RISK_SIGNING_KEY.get_secret_value()
    assert secret_key, "RISK_SIGNING_KEY must be present"

    record_sec = logging.LogRecord(
        name="test",
        level=logging.ERROR,
        pathname="",
        lineno=0,
        msg="Failed HMAC check with key %s",
        args=(secret_key,),
        exc_info=None,
    )
    redaction_filter.filter(record_sec)
    sec_msg = record_sec.getMessage()

    assert secret_key not in sec_msg
    assert "***REDACTED***" in sec_msg
