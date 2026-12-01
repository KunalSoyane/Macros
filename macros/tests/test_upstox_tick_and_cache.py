"""
tests/test_upstox_tick_and_cache.py — Tick-size rounding and per-day instrument cache tests (Tier U5).
"""
from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock, patch

import pytest

import core.data.instruments as inst_mod
from core.data.instruments import (
    _normalize_tick_rupees,
    get_daily_cache_key,
    get_tick_size,
    resolve_instrument_key,
    round_to_tick,
)
from core.engine import DEFAULT_ACTIVE_INSTRUMENTS


def test_all_54_equity_symbols_resolve_to_isin_key():
    equity_syms = [
        d["symbol"]
        for d in DEFAULT_ACTIVE_INSTRUMENTS
        if isinstance(d, dict) and d.get("segment", "EQUITY") == "EQUITY"
    ]
    assert len(equity_syms) == 54
    for sym in equity_syms:
        key = resolve_instrument_key(sym)
        assert key.startswith("NSE_EQ|INE"), f"{sym} -> {key}"


def test_normalize_tick_paise_to_rupees():
    assert _normalize_tick_rupees(1.0) == 0.01
    assert _normalize_tick_rupees(5.0) == 0.05
    assert _normalize_tick_rupees(10.0) == 0.10
    assert _normalize_tick_rupees(50.0) == 0.50
    assert _normalize_tick_rupees(100.0) == 1.00


def test_round_to_tick_non_005_symbols():
    # OLAELEC (tick=0.01)
    assert round_to_tick(30.543, 0.01) == 30.54
    assert round_to_tick(30.547, 0.01) == 30.55
    # HAL (tick=0.50)
    assert round_to_tick(4123.37, 0.50) == 4123.5
    assert round_to_tick(4123.12, 0.50) == 4123.0
    # MARUTI (tick=1.00)
    assert round_to_tick(11456.6, 1.00) == 11457.0


def test_upstox_broker_rounds_limit_price_to_symbol_tick_not_hardcoded_005():
    """Verify UpstoxLiveBroker uses symbol tick_size (e.g. HAL 0.50 or OLAELEC 0.01), not hardcoded 0.05."""
    from types import SimpleNamespace
    from exec.upstox_broker import UpstoxLiveBroker

    mock_r = MagicMock()
    mock_r.get.return_value = b"live_tok"
    broker = UpstoxLiveBroker(redis_client=mock_r, alerter=MagicMock())

    mock_post_resp = MagicMock(status_code=200)
    mock_post_resp.json.return_value = {"status": "success", "data": {"order_id": "ORD123"}}
    mock_poll_resp = MagicMock(status_code=200)
    mock_poll_resp.json.return_value = {
        "status": "success",
        "data": {"status": "complete", "average_price": 4123.5, "filled_quantity": 1},
    }

    signed_order = {
        "order_id": "12345678-abcd",
        "symbol": "HAL",
        "side": "BUY",
        "qty": 1,
        "price": 4123.37,
        "sl": 4000.0,
        "tp": 4300.0,
        "order_type": "LIMIT",
        "product": "MIS",
        "segment": "EQUITY",
        "leverage": 1.0,
        "signature": "sig",
    }

    fake_settings = SimpleNamespace(
        LIVE_TRADING_ARMED=True,
        MACROS_ENV="live",
        UPSTOX_ORDER_TYPE="LIMIT",
        UPSTOX_POLL_TIMEOUT_SEC=10.0,
        UPSTOX_WHITELISTED_IP="1.2.3.4",
    )

    mock_session = MagicMock()
    mock_session.scalars.return_value.first.return_value = None

    with patch("exec.upstox_broker.settings", fake_settings), \
         patch("exec.upstox_broker.verify_order_signature", return_value=True), \
         patch("exec.upstox_broker.check_ip_whitelist", return_value=True), \
         patch("exec.upstox_broker._compliance.validate_leverage"), \
         patch("exec.upstox_broker.resolve_instrument_key", return_value="NSE_EQ|INE066F01020"), \
         patch("exec.upstox_broker.get_tick_size", return_value=0.50), \
         patch("httpx.Client.post", return_value=mock_post_resp) as mock_post, \
         patch("httpx.Client.get", return_value=mock_poll_resp), \
         patch("exec.upstox_broker.get_db_session") as mock_db, \
         patch("time.sleep"):
        mock_db.return_value.__enter__.return_value = mock_session
        res = broker.execute_order(signed_order)

    assert mock_post.call_count == 1
    assert mock_post.call_args.kwargs["json"]["price"] == 4123.5  # NOT 4123.35!
    assert res["status"] == "FILLED"


def test_per_day_cache_used_by_resolve_and_tick():
    today_str = date.today().isoformat()
    key = get_daily_cache_key(date.today())
    assert today_str in key
    inst_mod._MAPPING_CACHE = {"HAL": "NSE_EQ|INE066F01020"}
    inst_mod._MAPPING_CACHE_DATE = date.today()
    inst_mod._TICK_CACHE = {"HAL": 0.50}
    inst_mod._TICK_CACHE_DATE = date.today()
    try:
        assert resolve_instrument_key("HAL", redis_client=MagicMock()) == "NSE_EQ|INE066F01020"
        assert get_tick_size("HAL", redis_client=MagicMock()) == 0.50
    finally:
        inst_mod._MAPPING_CACHE = None
        inst_mod._MAPPING_CACHE_DATE = None
        inst_mod._TICK_CACHE = None
        inst_mod._TICK_CACHE_DATE = None
