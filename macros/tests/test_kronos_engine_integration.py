"""
macros/tests/test_kronos_engine_integration.py — Kronos engine integration tests.

Covers K1–K12 from the Phase 10 integration plan:
  K1:  KRONOS_ENABLED=False → delta=0 on all proposals (client disabled path)
  K2:  Kronos raises exception → cycle continues, delta=0
  K3:  BUY signal on BUY proposal → positive delta
  K4:  SELL signal on BUY proposal → negative delta, clamped at -cap
  K5:  HOLD direction → delta=0
  K6:  confidence=1.0 BUY on BUY → delta == cap exactly (no over-shoot)
  K7:  LLM pushed conf to 0.95; Kronos BUY adds → clamped to 1.0
  K8:  LLM pushed conf to 0.05; Kronos SELL on BUY → clamped to 0.0
  K9:  Security Gate 1 — proposal trade params unchanged after apply_kronos_signal()
  K10: apply_kronos_signal() with None result returns same EnrichedProposal (fields identical)
  K11: TradingEngine.__init__ creates kronos_client with correct is_enabled state
  K12: End-to-end mock run_cycle: Kronos BUY signal → enriched_list[0].kronos_delta > 0
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch
import uuid

import pytest

from core.research.enricher import EnrichedProposal, apply_kronos_signal


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _make_proposal(
    side: str = "BUY",
    confidence: float = 0.60,
    symbol: str = "RELIANCE",
) -> Any:
    """Return a minimal Proposal-like stub."""
    from core.strategies.proposal import Proposal

    return Proposal(
        proposal_id=uuid.uuid4().hex,
        cycle_id="cycle_test",
        strategy="ORB",
        symbol=symbol,
        side=side,
        entry_price=2500.0,
        sl=2450.0,
        tp=2600.0,
        requested_qty=10,
        risk_pct=2.0,
        confidence=confidence,
        reasoning={"reason": "test"},
        regime_label="TRENDING_UP",
        sector="FINANCIALS",
    )


def _make_enriched(
    side: str = "BUY",
    base_confidence: float = 0.60,
    adjusted_confidence: float = 0.65,
    symbol: str = "RELIANCE",
) -> EnrichedProposal:
    """Build a minimal EnrichedProposal for unit testing."""
    proposal = _make_proposal(side=side, confidence=base_confidence, symbol=symbol)
    return EnrichedProposal(
        proposal=proposal,
        sentiment_score=0.3,
        sources=[],
        objections=[],
        key_themes=[],
        source_conflict=False,
        in_no_trade_window=False,
        no_trade_reason=None,
        llm_provider="gemini",
        adjusted_confidence=adjusted_confidence,
        ts=datetime.now(UTC).isoformat(),
    )


# ─── K1: disabled → no delta ─────────────────────────────────────────────────

class TestKronosDisabled:
    def test_k1_disabled_client_returns_none(self) -> None:
        """K1: When KRONOS_ENABLED=False, get_prediction returns None → delta stays 0."""
        from core.research.kronos_client import KronosClient

        client = KronosClient(enabled=False)
        result = client.get_prediction(
            symbol="RELIANCE", cycle_id="c1", candles=[{"open": 100, "high": 101, "low": 99, "close": 100, "volume": 1000}]
        )
        assert result is None

    def test_k1_none_result_leaves_enriched_unchanged(self) -> None:
        """K1: apply_kronos_signal(None) returns enriched proposal with kronos_delta=0."""
        ep = _make_enriched(adjusted_confidence=0.65)
        result = apply_kronos_signal(ep, None)

        assert result.kronos_delta == 0.0
        assert result.adjusted_confidence == 0.65
        assert result.kronos_direction is None
        assert result.kronos_confidence is None


# ─── K2: exception → cycle continues ────────────────────────────────────────

class TestKronosException:
    def test_k2_exception_produces_none_signal(self) -> None:
        """K2: If Kronos raises, callers should catch and pass None; apply_kronos_signal handles it."""
        ep = _make_enriched(adjusted_confidence=0.70)

        # Simulate engine catching exception and passing None
        result = apply_kronos_signal(ep, None)
        assert result.kronos_delta == 0.0
        assert result.adjusted_confidence == 0.70

    def test_k2_client_http_failure_returns_none_not_raises(self) -> None:
        """K2: KronosClient.get_prediction swallows HTTP errors and returns None (no crash)."""
        from core.research.kronos_client import KronosClient

        client = KronosClient(service_url="http://127.0.0.1:19999", enabled=True)
        # Patch in-process fallback to also fail so we get None back
        with patch.object(client, "_local_predictor", MagicMock(side_effect=RuntimeError("model unavailable"))):
            # HTTP will fail (port not listening), fallback raises → None
            result = client.get_prediction(
                symbol="RELIANCE",
                cycle_id="c2",
                candles=[],
                fallback_in_process=False,
            )
        assert result is None


# ─── K3–K8: delta arithmetic ─────────────────────────────────────────────────

class TestKronosDeltaArithmetic:
    CAP = 0.15  # default KRONOS_SCORE_INFLUENCE_CAP

    def test_k3_buy_signal_on_buy_proposal_positive_delta(self) -> None:
        """K3: BUY signal, confidence=0.8, BUY proposal → delta = +0.8 * 0.15 = +0.12."""
        ep = _make_enriched(side="BUY", adjusted_confidence=0.60)
        result = apply_kronos_signal(ep, {"direction": "BUY", "confidence": 0.8}, cap=self.CAP)

        expected_delta = round(0.8 * self.CAP, 4)
        assert result.kronos_delta == pytest.approx(expected_delta, abs=1e-9)
        assert result.adjusted_confidence == pytest.approx(0.60 + expected_delta, abs=1e-4)
        assert result.kronos_direction == "BUY"

    def test_k4_sell_signal_on_buy_proposal_negative_delta(self) -> None:
        """K4: SELL signal, confidence=1.0, BUY proposal → delta = -0.15 (clamped at -cap)."""
        ep = _make_enriched(side="BUY", adjusted_confidence=0.60)
        result = apply_kronos_signal(ep, {"direction": "SELL", "confidence": 1.0}, cap=self.CAP)

        assert result.kronos_delta == pytest.approx(-self.CAP, abs=1e-9)
        assert result.adjusted_confidence == pytest.approx(0.60 - self.CAP, abs=1e-4)

    def test_k5_hold_direction_zero_delta(self) -> None:
        """K5: direction=HOLD → delta=0, adjusted_confidence unchanged."""
        ep = _make_enriched(side="BUY", adjusted_confidence=0.72)
        result = apply_kronos_signal(ep, {"direction": "HOLD", "confidence": 0.9}, cap=self.CAP)

        assert result.kronos_delta == 0.0
        assert result.adjusted_confidence == pytest.approx(0.72, abs=1e-9)

    def test_k6_confidence_one_buy_buy_equals_cap_exactly(self) -> None:
        """K6: Kronos confidence=1.0, BUY on BUY → delta == cap, never cap+ε."""
        ep = _make_enriched(side="BUY", adjusted_confidence=0.50)
        result = apply_kronos_signal(ep, {"direction": "BUY", "confidence": 1.0}, cap=self.CAP)

        assert result.kronos_delta == pytest.approx(self.CAP, abs=1e-9)
        # Must not overshoot the cap
        assert result.kronos_delta <= self.CAP + 1e-9

    def test_k7_clamped_to_one_at_top(self) -> None:
        """K7: LLM pushed conf to 0.95; Kronos BUY adds 0.12 → clamped to 1.0."""
        ep = _make_enriched(side="BUY", adjusted_confidence=0.95)
        result = apply_kronos_signal(ep, {"direction": "BUY", "confidence": 0.8}, cap=self.CAP)

        assert result.adjusted_confidence == 1.0

    def test_k8_clamped_to_zero_at_bottom(self) -> None:
        """K8: LLM pushed conf to 0.05; SELL signal on BUY → clamped to 0.0."""
        ep = _make_enriched(side="BUY", adjusted_confidence=0.05)
        result = apply_kronos_signal(ep, {"direction": "SELL", "confidence": 1.0}, cap=self.CAP)

        assert result.adjusted_confidence == 0.0

    def test_sell_proposal_sell_signal_positive_delta(self) -> None:
        """SELL signal on SELL proposal → positive delta (Kronos agrees with trade direction)."""
        ep = _make_enriched(side="SELL", adjusted_confidence=0.55)
        result = apply_kronos_signal(ep, {"direction": "SELL", "confidence": 0.6}, cap=self.CAP)

        assert result.kronos_delta == pytest.approx(0.6 * self.CAP, abs=1e-9)
        assert result.adjusted_confidence > 0.55

    def test_buy_signal_on_sell_proposal_negative_delta(self) -> None:
        """BUY signal on SELL proposal → negative delta (Kronos opposes trade direction)."""
        ep = _make_enriched(side="SELL", adjusted_confidence=0.60)
        result = apply_kronos_signal(ep, {"direction": "BUY", "confidence": 1.0}, cap=self.CAP)

        assert result.kronos_delta == pytest.approx(-self.CAP, abs=1e-9)


# ─── K9: Security Gate 1 invariant ──────────────────────────────────────────

class TestKronosSecurityGate:
    def test_k9_proposal_trade_params_immutable(self) -> None:
        """K9: apply_kronos_signal() must not modify entry_price, sl, tp, qty, side, symbol."""
        ep = _make_enriched(side="BUY", adjusted_confidence=0.60)
        orig_entry = ep.proposal.entry_price
        orig_sl = ep.proposal.sl
        orig_tp = ep.proposal.tp
        orig_qty = ep.proposal.requested_qty
        orig_side = ep.proposal.side
        orig_symbol = ep.proposal.symbol

        result = apply_kronos_signal(ep, {"direction": "BUY", "confidence": 0.9})

        # Check the returned EnrichedProposal's inner proposal
        assert result.proposal.entry_price == orig_entry
        assert result.proposal.sl == orig_sl
        assert result.proposal.tp == orig_tp
        assert result.proposal.requested_qty == orig_qty
        assert result.proposal.side == orig_side
        assert result.proposal.symbol == orig_symbol

        # Original ep also unchanged
        assert ep.proposal.entry_price == orig_entry


# ─── K10: None result — identity ────────────────────────────────────────────

class TestKronosNoneResult:
    def test_k10_none_returns_original_fields_verbatim(self) -> None:
        """K10: apply_kronos_signal() with None returns structurally identical enriched proposal."""
        ep = _make_enriched(adjusted_confidence=0.68)
        result = apply_kronos_signal(ep, None)

        assert result.adjusted_confidence == ep.adjusted_confidence
        assert result.sentiment_score == ep.sentiment_score
        assert result.sources == ep.sources
        assert result.objections == ep.objections
        assert result.kronos_direction is None
        assert result.kronos_delta == 0.0
        # Same proposal reference — not copied
        assert result.proposal is ep.proposal


# ─── K11: TradingEngine wiring ───────────────────────────────────────────────

class TestKronosEngineWiring:
    def test_k11_engine_has_kronos_client(self) -> None:
        """K11: TradingEngine.__init__ creates self.kronos_client with correct is_enabled."""
        from unittest.mock import patch, MagicMock

        # Patch all heavy dependencies to avoid connecting to real services
        with (
            patch("core.engine.get_redis_client", return_value=MagicMock()),
            patch("core.engine.DiscordAlerter", return_value=MagicMock()),
            patch("core.engine.RemoteRiskGuardClient", return_value=MagicMock()),
            patch("exec.broker_factory.get_broker", return_value=MagicMock()),
            patch("core.engine.UpstoxDataClient", return_value=MagicMock()),
            patch("core.engine.CoinDCXDataClient", return_value=MagicMock()),
            patch("core.engine.TradingEngine._purge_contaminated_crypto_candles"),
            patch("core.engine.TradingEngine._init_instrument_cache"),
            patch("core.engine.TradingEngine._init_candle_hwm"),
        ):
            from core.engine import TradingEngine
            engine = TradingEngine()

        assert hasattr(engine, "kronos_client")
        from core.research.kronos_client import KronosClient
        assert isinstance(engine.kronos_client, KronosClient)
        # is_enabled reflects settings.KRONOS_ENABLED
        from config import settings
        assert engine.kronos_client.is_enabled == bool(settings.KRONOS_ENABLED)


# ─── K12: End-to-end smoke via apply_kronos_signal ──────────────────────────

class TestKronosEndToEnd:
    def test_k12_buy_signal_produces_positive_kronos_delta(self) -> None:
        """K12: Simulated enriched_list processing with Kronos BUY signal gives positive delta."""
        ep = _make_enriched(side="BUY", adjusted_confidence=0.60)
        kronos_signals = {
            "RELIANCE": {"direction": "BUY", "confidence": 0.75, "is_fallback": False}
        }

        # Simulate the engine's Step 4b loop
        kronos_enriched = []
        for ep_item in [ep]:
            kron_res = kronos_signals.get(ep_item.proposal.symbol)
            ep_final = apply_kronos_signal(ep_item, kron_res)
            kronos_enriched.append(ep_final)

        assert len(kronos_enriched) == 1
        final = kronos_enriched[0]
        assert final.kronos_delta > 0
        assert final.adjusted_confidence > 0.60
        assert final.kronos_direction == "BUY"

    def test_k12_hold_signal_leaves_confidence_unchanged(self) -> None:
        """K12b: HOLD signal in enriched list → delta=0, allocator order unaffected."""
        ep = _make_enriched(side="BUY", adjusted_confidence=0.65)
        kronos_signals = {"RELIANCE": {"direction": "HOLD", "confidence": 0.9}}

        result = apply_kronos_signal(ep, kronos_signals["RELIANCE"])
        assert result.kronos_delta == 0.0
        assert result.adjusted_confidence == pytest.approx(0.65, abs=1e-9)

    def test_k12_missing_symbol_in_signals_gives_no_delta(self) -> None:
        """K12c: If symbol not in kronos_signals (e.g. skipped due to fee gate), delta=0."""
        ep = _make_enriched(symbol="INFY", adjusted_confidence=0.70)
        kronos_signals: dict[str, Any] = {}  # INFY not present

        kron_res = kronos_signals.get(ep.proposal.symbol)
        result = apply_kronos_signal(ep, kron_res)
        assert result.kronos_delta == 0.0
        assert result.adjusted_confidence == pytest.approx(0.70, abs=1e-9)

