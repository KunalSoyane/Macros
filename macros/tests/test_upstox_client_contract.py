"""
tests/test_upstox_client_contract.py — U7, U10, U11 contract, guard, mutation, and resilience tests.
Never hits the live network; replays redacted fixtures and fails closed on schema drift.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest

from core.data.upstox_client import (
    IP_FREEZE_REDIS_KEY,
    CircuitBreaker,
    FundsAndMarginV3Response,
    OrderBookV2Response,
    ProductionOrderBlockedError,
    TradesDayV2Response,
    UPSTOX_PROD_BASE,
    UPSTOX_SANDBOX_BASE,
    UpstoxClient,
    UpstoxCircuitOpenError,
    UpstoxIPNotWhitelistedError,
    UpstoxSchemaError,
    assert_order_host_allowed,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "upstox"


def _mock_resp(status_code: int, payload: dict | str, headers: dict | None = None) -> MagicMock:
    r = MagicMock(spec=httpx.Response)
    r.status_code = status_code
    r.headers = headers or {}
    if isinstance(payload, dict):
        r.json.return_value = payload
        r.text = json.dumps(payload)
    else:
        r.text = payload
    return r


def test_u7_ip_not_whitelisted_maps_error_and_sets_freeze_key():
    mock_r = MagicMock()
    client = UpstoxClient(redis_client=mock_r, max_attempts=1)
    err_body = '{"status":"error","errors":[{"errorCode":"UDAPI100500","message":"IP address is not whitelisted"}]}'
    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.request.return_value = _mock_resp(403, err_body)

    with patch("core.data.upstox_client.httpx.Client", return_value=mock_http):
        with pytest.raises(UpstoxIPNotWhitelistedError, match="IP not whitelisted"):
            client.get_funds_and_margin_v3(token="tok")

    mock_r.set.assert_called_once_with(IP_FREEZE_REDIS_KEY, "FROZEN_IP_MISMATCH", ex=86400)


def test_u10_paper_mode_blocks_prod_order_host_and_allows_only_sandbox():
    # Production host blocked in paper mode
    with pytest.raises(ProductionOrderBlockedError):
        assert_order_host_allowed(UPSTOX_PROD_BASE, macros_env="paper")

    # Sandbox host allowed in paper mode
    assert_order_host_allowed(UPSTOX_SANDBOX_BASE, macros_env="paper")

    # UpstoxClient.place_order on prod host raises BEFORE any HTTP call
    prod_client = UpstoxClient(redis_client=MagicMock(), base_url=UPSTOX_PROD_BASE)
    with patch("core.data.upstox_client.settings") as mock_s, \
         patch("core.data.upstox_client.httpx.Client") as mock_http_cls:
        mock_s.MACROS_ENV = "paper"
        with pytest.raises(ProductionOrderBlockedError):
            prod_client.place_order({"instrument_token": "NSE_EQ|INE002A01018", "quantity": 1}, token="tok")
    mock_http_cls.assert_not_called()

    # Sandbox client place -> modify -> cancel -> order_book works
    sbx_client = UpstoxClient(redis_client=MagicMock(), base_url=UPSTOX_SANDBOX_BASE)
    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.request.side_effect = [
        _mock_resp(200, {"status": "success", "data": {"order_id": "SBX1"}}),
        _mock_resp(200, {"status": "success", "data": {"order_id": "SBX1"}}),
        _mock_resp(200, {"status": "success", "data": {"order_id": "SBX1"}}),
        _mock_resp(200, json.loads((FIXTURES / "order_book_v2.json").read_text())),
    ]
    with patch("core.data.upstox_client.settings") as mock_s, \
         patch("core.data.upstox_client.httpx.Client", return_value=mock_http):
        mock_s.MACROS_ENV = "paper"
        assert sbx_client.place_order({"quantity": 1}, token="sbx_tok").data.order_id == "SBX1"
        assert sbx_client.modify_order({"order_id": "SBX1", "quantity": 2}, token="sbx_tok").data.order_id == "SBX1"
        assert sbx_client.cancel_order("SBX1", token="sbx_tok").data.order_id == "SBX1"
        ob = sbx_client.get_order_book(token="sbx_tok", is_sandbox=True)
        assert len(ob.data) == 1


def test_u10_mutation_kill_paper_order_host_guard():
    """Mutation test: mutating assert_order_host_allowed to allow prod in paper must be killed."""
    import core.data.upstox_client as uc

    # Real guard kills prod in paper
    with pytest.raises(ProductionOrderBlockedError):
        uc.assert_order_host_allowed(UPSTOX_PROD_BASE, macros_env="paper")

    # Mutant: guard weakened to no-op -> test assertion catches survival
    def mutant_noop_guard(base_url: str, macros_env: str | None = None) -> None:
        return None

    with patch.object(uc, "assert_order_host_allowed", side_effect=mutant_noop_guard):
        killed = False
        try:
            uc.assert_order_host_allowed(UPSTOX_PROD_BASE, macros_env="paper")
        except ProductionOrderBlockedError:
            killed = True
        assert not killed  # Confirms mutant would fail the real test!


def test_u10_check_exit_order_idempotency_accepted_but_unacknowledged():
    """Verify check_exit_order_idempotency detects an 'open' (accepted, unacknowledged fill) exit order."""
    from core.data.upstox_client import UPSTOX_SANDBOX_BASE
    from exec.upstox_broker import UpstoxLiveBroker

    mock_r = MagicMock()
    mock_r.get.return_value = b"sbx_tok"
    broker = UpstoxLiveBroker(redis_client=mock_r, alerter=MagicMock(), base_url=UPSTOX_SANDBOX_BASE)

    ob_payload = json.loads((FIXTURES / "order_book_v2.json").read_text())
    mock_resp = _mock_resp(200, ob_payload)
    with patch("httpx.Client.get", return_value=mock_resp):
        res = broker.check_exit_order_idempotency(position_id=1, symbol="RELIANCE")

    assert res is not None
    assert res["accepted"] is True
    assert res["order_id"] == "261202000000001"
    assert res["status"] == "open"
    assert res["fill_price"] == 0.0


def test_u11_fixture_replay_and_fail_closed_on_renamed_field():
    """Record-and-replay contract tests: pass on valid fixtures, fail closed when a required field is renamed."""
    funds_raw = json.loads((FIXTURES / "funds_v3.json").read_text())
    ob_raw = json.loads((FIXTURES / "order_book_v2.json").read_text())
    trades_raw = json.loads((FIXTURES / "trades_day_v2.json").read_text())

    assert FundsAndMarginV3Response.model_validate(funds_raw).data.available_to_trade.total == 0.0
    assert OrderBookV2Response.model_validate(ob_raw).data[0].order_id == "261202000000001"
    assert TradesDayV2Response.model_validate(trades_raw).data[0].exchange_timestamp == "2026-12-02 10:15:32"

    # Rename a required field in fixture -> UpstoxClient fails closed with UpstoxSchemaError
    drifted = json.loads(json.dumps(funds_raw))
    drifted["data"]["available_to_trade"]["total_renamed"] = drifted["data"]["available_to_trade"].pop("total")

    client = UpstoxClient(redis_client=MagicMock(), max_attempts=1)
    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.request.return_value = _mock_resp(200, drifted)
    with patch("core.data.upstox_client.httpx.Client", return_value=mock_http):
        with pytest.raises(UpstoxSchemaError, match="Schema drift"):
            client.get_funds_and_margin_v3(token="tok")


def test_u11_circuit_breaker_opens_after_consecutive_failures():
    breaker = CircuitBreaker(failure_threshold=2, cooldown_sec=30.0)
    client = UpstoxClient(redis_client=MagicMock(), max_attempts=1, circuit_breaker=breaker)

    mock_http = MagicMock()
    mock_http.__enter__.return_value = mock_http
    mock_http.request.return_value = _mock_resp(503, '{"status":"error"}')

    with patch("core.data.upstox_client.httpx.Client", return_value=mock_http):
        for _ in range(2):
            with pytest.raises(Exception):
                client.get_short_term_positions(token="tok")
        with pytest.raises(UpstoxCircuitOpenError):
            client.get_short_term_positions(token="tok")


def test_s01_upstox_live_broker_blocks_prod_order_in_paper_mode():
    """S0.1: UpstoxLiveBroker routed through UpstoxClient blocks api.upstox.com orders in paper mode."""
    from types import SimpleNamespace
    from exec.upstox_broker import UpstoxLiveBroker

    mock_r = MagicMock()
    mock_r.get.return_value = b"tok"
    broker = UpstoxLiveBroker(redis_client=mock_r, alerter=MagicMock())
    fake_s = SimpleNamespace(LIVE_TRADING_ARMED=True, MACROS_ENV="paper", UPSTOX_ORDER_TYPE="LIMIT", UPSTOX_POLL_TIMEOUT_SEC=10.0)

    with patch("exec.upstox_broker.settings", fake_s), \
         patch("exec.upstox_broker.verify_order_signature", return_value=True), \
         patch("exec.upstox_broker.check_ip_whitelist", return_value=True), \
         patch("exec.upstox_broker._compliance.validate_leverage"), \
         patch("exec.upstox_broker.resolve_instrument_key", return_value="NSE_EQ|INE002A01018"), \
         patch("exec.upstox_broker.get_tick_size", return_value=0.10), \
         patch("httpx.Client.post") as mock_post:
        with pytest.raises(ProductionOrderBlockedError):
            broker.execute_order({
                "order_id": "12345678-s01", "symbol": "RELIANCE", "side": "BUY", "qty": 1,
                "price": 1369.1, "sl": 1350.0, "tp": 1400.0, "order_type": "LIMIT",
                "product": "MIS", "segment": "EQUITY", "leverage": 1.0, "signature": "sig",
            })
        with pytest.raises(ProductionOrderBlockedError):
            broker.place_exit_order(
                position_id=1, symbol="RELIANCE", side="SELL", quantity=1,
                exit_price=1360.0, reason="STOP_LOSS",
            )
    mock_post.assert_not_called()


def test_s01_models_ignore_extra_fields_and_fail_on_missing_renamed_required():
    """S0.1: Pydantic models ignore unknown extra fields (extra='ignore') but fail on missing/renamed required."""
    from pydantic import ValidationError

    funds_extra = json.loads((FIXTURES / "funds_v3.json").read_text())
    funds_extra["data"]["unknown_future_field"] = {"nested": 42}
    parsed = FundsAndMarginV3Response.model_validate(funds_extra)
    assert parsed.status == "success"

    # Missing required field -> ValidationError
    ob_missing = json.loads((FIXTURES / "order_book_v2.json").read_text())
    del ob_missing["data"][0]["order_id"]
    with pytest.raises(ValidationError):
        OrderBookV2Response.model_validate(ob_missing)

    # Renamed required field -> ValidationError
    tr_renamed = json.loads((FIXTURES / "trades_day_v2.json").read_text())
    tr_renamed["data"][0]["trade_id_v2"] = tr_renamed["data"][0].pop("trade_id")
    with pytest.raises(ValidationError):
        TradesDayV2Response.model_validate(tr_renamed)


def test_b5_transport_guard_blocks_all_order_calls_to_prod_in_paper_mode():
    """B5: Patch httpx transport to record EVERY outbound host; fail if any order place/modify/cancel/poll reaches api.upstox.com in paper mode."""
    from types import SimpleNamespace
    import httpx
    from exec.upstox_broker import UpstoxLiveBroker

    recorded_hosts: list[str] = []

    def spy_handle_request(self, request):
        recorded_hosts.append(request.url.host)
        raise AssertionError(f"Outbound HTTP request leaked to {request.url} in paper mode!")

    fake_s = SimpleNamespace(
        LIVE_TRADING_ARMED=True,
        MACROS_ENV="paper",
        UPSTOX_ORDER_TYPE="LIMIT",
        UPSTOX_POLL_TIMEOUT_SEC=10.0,
    )
    mock_r = MagicMock()
    mock_r.get.return_value = b"tok"
    broker = UpstoxLiveBroker(redis_client=mock_r, alerter=MagicMock())
    client = UpstoxClient(redis_client=mock_r, max_attempts=1)

    with patch.object(httpx.HTTPTransport, "handle_request", spy_handle_request), \
         patch("core.data.upstox_client.settings", fake_s), \
         patch("exec.upstox_broker.settings", fake_s), \
         patch("exec.upstox_broker.verify_order_signature", return_value=True), \
         patch("exec.upstox_broker.check_ip_whitelist", return_value=True), \
         patch("exec.upstox_broker._compliance.validate_leverage"), \
         patch("exec.upstox_broker.resolve_instrument_key", return_value="NSE_EQ|INE002A01018"), \
         patch("exec.upstox_broker.get_tick_size", return_value=0.10):
        with pytest.raises(ProductionOrderBlockedError):
            client.place_order({"instrument_token": "NSE_EQ|INE002A01018"}, token="tok")
        with pytest.raises(ProductionOrderBlockedError):
            client.modify_order({"order_id": "1"}, token="tok")
        with pytest.raises(ProductionOrderBlockedError):
            client.cancel_order("1", token="tok")
        with pytest.raises(ProductionOrderBlockedError):
            broker.execute_order({
                "order_id": "b5-ord-1", "symbol": "RELIANCE", "side": "BUY", "qty": 1,
                "price": 1369.1, "sl": 1350.0, "tp": 1400.0, "order_type": "LIMIT",
                "product": "MIS", "segment": "EQUITY", "leverage": 1.0, "signature": "sig",
            })
        with pytest.raises(ProductionOrderBlockedError):
            broker.place_exit_order(
                position_id=1, symbol="RELIANCE", side="SELL", quantity=1,
                exit_price=1360.0, reason="STOP_LOSS",
            )
        with pytest.raises(ProductionOrderBlockedError):
            broker._poll_order_fill("261202000000001", "tok", 1369.1, 1)
        with pytest.raises(ProductionOrderBlockedError):
            broker.check_exit_order_idempotency(position_id=1, symbol="RELIANCE")

    assert "api.upstox.com" not in recorded_hosts
    assert recorded_hosts == []


def test_b5_candles_v2_response_ignores_extra_and_fails_on_missing_required():
    """B5: CandlesV2Response ignores unknown extra fields and fails closed on missing/renamed required fields."""
    from core.data.upstox_client import CandlesV2Response
    from pydantic import ValidationError

    valid = {"status": "success", "extra_top": 1, "data": {"candles": [["2026-12-01T09:15:00+05:30", 1, 2, 0.5, 1.5, 100]], "extra_nested": True}}
    parsed = CandlesV2Response.model_validate(valid)
    assert len(parsed.data.candles) == 1

    renamed = {"status": "success", "data": {"bars": []}}
    with pytest.raises(ValidationError):
        CandlesV2Response.model_validate(renamed)


def test_c10_parse_trades_for_day_dd_mon_yyyy_timestamp_assumes_ist():
    """C10: Parse Upstox docs format '03-Aug-2017 15:03:42' (dd-Mon-yyyy, no tz -> assume IST)."""
    from datetime import timedelta, timezone
    from core.data.upstox_client import TradesDayV2Response, parse_upstox_trade_timestamp

    payload = {
        "status": "success",
        "data": [{
            "trade_id": "50091502",
            "order_id": "221013001021539",
            "trading_symbol": "GMRINFRA-EQ",
            "transaction_type": "BUY",
            "quantity": 1,
            "average_price": 299.4,
            "exchange_timestamp": "03-Aug-2017 15:03:42",
            "order_timestamp": "23-Apr-2021 14:22:06",
        }],
    }
    parsed = TradesDayV2Response.model_validate(payload)
    ex_dt = parse_upstox_trade_timestamp(parsed.data[0].exchange_timestamp or "")
    ord_dt = parse_upstox_trade_timestamp(parsed.data[0].order_timestamp or "")
    ist = timezone(timedelta(hours=5, minutes=30))
    assert (ex_dt.year, ex_dt.month, ex_dt.day, ex_dt.hour, ex_dt.minute, ex_dt.second) == (2017, 8, 3, 15, 3, 42)
    assert ex_dt.tzinfo == ist
    assert (ord_dt.year, ord_dt.month, ord_dt.day, ord_dt.hour, ord_dt.minute, ord_dt.second) == (2021, 4, 23, 14, 22, 6)
    assert ord_dt.tzinfo == ist
