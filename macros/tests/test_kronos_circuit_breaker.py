"""
macros/tests/test_kronos_circuit_breaker.py — Verification of Kronos Circuit Breaker.

Tests:
1. After N consecutive failures, circuit breaker trips (is_circuit_open == True).
2. While circuit is open, HTTP call is skipped immediately (zero latency), returning None.
3. While unhealthy/open, Kronos influence on proposal is 0.0.
4. Successful call resets failure count and closes circuit.
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock, patch
import pytest

from core.research.kronos_client import KronosClient
from core.research.enricher import EnrichedProposal, apply_kronos_signal
from core.strategies.proposal import Proposal


def test_kronos_circuit_breaker_trips_after_n_failures():
    """Verify that circuit breaker opens after N consecutive failures."""
    client = KronosClient(enabled=True, timeout_seconds=0.1)
    client.failure_threshold = 3
    client.cooldown_seconds = 60.0

    assert not client.is_circuit_open()
    assert client.is_healthy

    # Mock failing HTTP call
    with patch("httpx.Client.post", side_effect=Exception("Connection refused")):
        # Failure 1
        res1 = client.get_prediction("RELIANCE", "c1", [])
        assert not client.is_circuit_open()

        # Failure 2
        res2 = client.get_prediction("RELIANCE", "c1", [])
        assert not client.is_circuit_open()

        # Failure 3 -> should trip
        res3 = client.get_prediction("RELIANCE", "c1", [])
        assert client.is_circuit_open()
        assert not client.is_healthy


def test_kronos_circuit_breaker_skips_http_when_open():
    """Verify that when circuit is open, HTTP call is not executed at all."""
    client = KronosClient(enabled=True, timeout_seconds=0.1)
    client.failure_threshold = 2
    client.cooldown_seconds = 100.0

    # Trip breaker
    client.record_failure()
    client.record_failure()
    assert client.is_circuit_open()

    # Call get_prediction while open; httpx.Client.post must NOT be called
    with patch("httpx.Client.post") as mock_post:
        t0 = time.perf_counter()
        res = client.get_prediction("TCS", "c1", [])
        latency = time.perf_counter() - t0

        assert res is None
        assert mock_post.call_count == 0
        assert latency < 0.05  # sub-millisecond return


def test_kronos_influence_zero_when_circuit_open():
    """Verify that when circuit is open, Kronos influence delta is 0.0."""
    client = KronosClient(enabled=True)
    client.record_failure()
    client.record_failure()
    client.record_failure()
    assert client.is_circuit_open()

    pred = client.get_prediction("INFY", "c1", [])
    assert pred is None

    prop = Proposal(
        strategy="momentum",
        symbol="INFY",
        side="BUY",
        entry_price=1800.0,
        sl=1780.0,
        tp=1840.0,
        requested_qty=10,
        risk_pct=1.0,
        confidence=0.7,
        reasoning={},
        regime_label="BULLISH_TREND",
        sector="TECH",
    )
    enriched = EnrichedProposal(
        proposal=prop,
        sentiment_score=0.0,
        sources=[],
        objections=[],
        key_themes=[],
        source_conflict=False,
        in_no_trade_window=False,
        no_trade_reason=None,
        llm_provider="mock",
        adjusted_confidence=0.7,
    )
    final = apply_kronos_signal(enriched, pred)

    assert final.kronos_delta == 0.0
    assert final.kronos_direction is None
    assert final.adjusted_confidence == 0.7


def test_kronos_circuit_breaker_resets_on_success():
    """Verify that a successful response resets failure count."""
    client = KronosClient(enabled=True)
    client.failure_threshold = 3
    client.record_failure()
    client.record_failure()
    assert client._consecutive_failures == 2

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"direction": "BUY", "confidence": 0.85}

    with patch("httpx.Client.post", return_value=mock_resp):
        res = client.get_prediction("HDFCBANK", "c1", [])
        assert res is not None
        assert client._consecutive_failures == 0
        assert not client.is_circuit_open()
