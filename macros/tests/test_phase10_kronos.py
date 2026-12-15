"""
macros/tests/test_phase10_kronos.py — Phase 10 Kronos Model Signal Test Suite.

Covers:
  - Security Gate 1: Model weights pinned by repo & revision; trust_remote_code=False enforced.
  - Security Gate 2: Kronos container environment has zero broker credentials; non-root user; 3G mem_limit.
  - Feature extraction and sequence normalization from candle history.
  - Mathematical model inference and fallback prediction engine.
  - Accuracy tracker and Brier calibration score calculation.
  - Kronos FastAPI service endpoints (/health, /predict, /accuracy).
  - Core KronosClient clean disablement and graceful fallback on network failure.
  - Dashboard API integration endpoints.
"""

from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import pytest
from fastapi.testclient import TestClient

from config import settings
from core.research.kronos_client import KronosClient
from dashboard.app import app as dashboard_app
from kronos.accuracy import KronosAccuracyMetrics, KronosAccuracyTracker
from kronos.config import KronosConfig, get_kronos_config
from kronos.model import KronosModel, SecurityViolation
from kronos.predictor import KronosPredictionResult, KronosPredictor
from kronos.service import app as kronos_service_app


# ─── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def sample_candles() -> list[dict[str, Any]]:
    """Generate 30 sample 5-minute candles for feature extraction."""
    candles = []
    base_price = 100.0
    for i in range(30):
        o = base_price + i * 0.2
        c = o + (0.5 if i % 2 == 0 else -0.3)
        h = max(o, c) + 0.4
        l = min(o, c) - 0.4
        v = 1000.0 + i * 50
        candles.append({"open": o, "high": h, "low": l, "close": c, "volume": v})
    return candles


# ─── 1. Security Gate 1: Pinned Weights & Remote Code Execution Gate ──────────

class TestKronosSecurityGateModelPinning:
    """
    Security Gate 1:
    - Model weights fetched from official pinned repo and revision.
    - trust_remote_code is strictly False; setting to True raises SecurityViolation.
    """

    def test_default_config_has_pinned_repo_and_revision(self) -> None:
        cfg = get_kronos_config()
        assert cfg.model_id == "NeoQuasar/Kronos-mini"
        assert cfg.model_revision != ""
        assert cfg.model_revision == "v1.0.0"
        assert cfg.trust_remote_code is False

    def test_trust_remote_code_forbidden_in_model_loader(self) -> None:
        """Explicitly verify that trust_remote_code=True is blocked."""
        bad_config = KronosConfig(
            model_id="malicious/repo",
            model_revision="main",
            trust_remote_code=True,
        )
        with pytest.raises(SecurityViolation, match="trust_remote_code must not be True"):
            KronosModel(bad_config)

    def test_ast_scan_trust_remote_code_in_source(self) -> None:
        """AST check ensuring no source file in kronos/ sets trust_remote_code=True."""
        kronos_dir = Path(__file__).resolve().parent.parent / "kronos"
        for py_file in kronos_dir.glob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.keyword) and node.arg == "trust_remote_code":
                    if isinstance(node.value, ast.Constant):
                        assert node.value.value is False, (
                            f"SECURITY VIOLATION: trust_remote_code=True found in {py_file.name}!"
                        )


# ─── 2. Security Gate 2: Container Credential Isolation ────────────────────────

class TestKronosSecurityGateContainerIsolation:
    """
    Security Gate 2:
    - Kronos container environment has zero broker credentials.
    - Memory limit is capped at 3g.
    - Non-root user 1000:1000.
    """

    def test_docker_compose_kronos_service_has_no_broker_credentials(self) -> None:
        compose_path = Path(__file__).resolve().parent.parent / "docker-compose.yml"
        assert compose_path.exists(), "docker-compose.yml not found"

        content = compose_path.read_text(encoding="utf-8")
        assert "kronos:" in content

        # Extract kronos service block
        kronos_section = content.split("kronos:")[1].split("\n\n")[0]

        # Forbidden broker secrets
        forbidden_keys = [
            "UPSTOX_API_KEY",
            "UPSTOX_SECRET",
            "UPSTOX_PIN",
            "UPSTOX_TOTP_SECRET",
            "COINDCX_API_KEY",
            "COINDCX_API_SECRET",
            "RISK_SIGNING_KEY",
            "SESSION_SECRET",
            "DASHBOARD_PASSWORD_HASH",
        ]
        for key in forbidden_keys:
            assert key not in kronos_section, (
                f"SECURITY VIOLATION: {key} leaked into kronos service definition in docker-compose.yml!"
            )

        # Verify non-root user
        assert 'user: "1000:1000"' in kronos_section

        # Verify memory limit
        assert "mem_limit: 3g" in kronos_section

        # Verify profiles tag
        assert "profiles: [kronos]" in kronos_section

    def test_ast_scan_kronos_package_has_no_broker_key_references(self) -> None:
        """Verify python files in kronos/ never import or reference broker keys."""
        kronos_dir = Path(__file__).resolve().parent.parent / "kronos"
        forbidden_strings = ["UPSTOX_API_KEY", "COINDCX_API_KEY", "RISK_SIGNING_KEY"]
        for py_file in kronos_dir.glob("*.py"):
            text = py_file.read_text(encoding="utf-8")
            for forbidden in forbidden_strings:
                assert forbidden not in text, (
                    f"CRITICAL: {forbidden} referenced in {py_file.name}!"
                )


# ─── 3. Feature Extraction & Predictor ─────────────────────────────────────────

class TestKronosPredictor:
    """Verify feature normalization and prediction output structure."""

    def test_extract_features_shape_and_values(self, sample_candles: list[dict[str, Any]]) -> None:
        predictor = KronosPredictor()
        features = predictor.extract_features(sample_candles)

        assert isinstance(features, list)
        assert len(features) == predictor.config.max_sequence_length
        assert all(isinstance(x, (float, int)) for x in features)
        # Check finite values
        assert not any(x != x for x in features)  # No NaNs

    def test_extract_features_empty_candles(self) -> None:
        predictor = KronosPredictor()
        features = predictor.extract_features([])
        assert len(features) == predictor.config.max_sequence_length
        assert all(x == 0.0 for x in features)

    def test_predict_symbol_produces_valid_result(self, sample_candles: list[dict[str, Any]]) -> None:
        predictor = KronosPredictor()
        result = predictor.predict_symbol(
            symbol="INFY",
            cycle_id="cycle_20261022_1200",
            candles=sample_candles,
        )

        assert isinstance(result, KronosPredictionResult)
        assert result.symbol == "INFY"
        assert result.cycle_id == "cycle_20261022_1200"
        assert result.direction in ("BUY", "SELL", "HOLD")
        assert 0.0 <= result.confidence <= 1.0
        assert isinstance(result.expected_return_pct, float)
        assert result.model_id == "NeoQuasar/Kronos-mini"
        assert result.model_revision == "v1.0.0"

        dict_res = result.to_dict()
        assert dict_res["symbol"] == "INFY"
        assert dict_res["direction"] in ("BUY", "SELL", "HOLD")


# ─── 4. Accuracy & Brier Calibration Score ─────────────────────────────────────

class TestKronosAccuracy:
    """Verify Brier score calculation and empirical accuracy tracking."""

    def test_brier_score_edge_cases(self) -> None:
        tracker = KronosAccuracyTracker()

        # Perfect confidence (1.0) on WIN -> (1.0 - 1.0)^2 = 0.0
        assert tracker.compute_brier_score(1.0, "WIN") == 0.0

        # Completely wrong confidence (1.0) on LOSS -> (1.0 - 0.0)^2 = 1.0
        assert tracker.compute_brier_score(1.0, "LOSS") == 1.0

        # Non-committal 0.5 on WIN -> (0.5 - 1.0)^2 = 0.25
        assert tracker.compute_brier_score(0.5, "WIN") == 0.25

        # Non-committal 0.5 on LOSS -> (0.5 - 0.0)^2 = 0.25
        assert tracker.compute_brier_score(0.5, "LOSS") == 0.25

    def test_evaluate_from_records_metrics(self) -> None:
        tracker = KronosAccuracyTracker()
        records = [
            {"predicted_confidence": 0.8, "actual_outcome": "WIN", "realized_pnl": 150.0},
            {"predicted_confidence": 0.7, "actual_outcome": "WIN", "realized_pnl": 80.0},
            {"predicted_confidence": 0.9, "actual_outcome": "LOSS", "realized_pnl": -100.0},
            {"predicted_confidence": 0.5, "actual_outcome": "BREAKEVEN", "realized_pnl": 0.0},
            {"predicted_confidence": 0.6, "actual_outcome": None},  # Unresolved
        ]
        metrics = tracker.evaluate_from_records(records)

        assert metrics.total_predictions == 5
        assert metrics.resolved_count == 4
        assert metrics.wins == 2
        assert metrics.losses == 1
        assert metrics.breakevens == 1
        assert metrics.win_rate == pytest.approx(2 / 3, abs=0.01)  # 2 wins / (2+1)
        assert metrics.directional_accuracy == 0.5  # 2 wins / 4 resolved
        assert metrics.total_realized_pnl == pytest.approx(130.0, abs=0.01)
        assert 0.0 <= metrics.mean_brier_score <= 1.0

    def test_evaluate_empty_records(self) -> None:
        tracker = KronosAccuracyTracker()
        metrics = tracker.evaluate_from_records([])
        assert metrics.total_predictions == 0
        assert metrics.resolved_count == 0
        assert metrics.win_rate == 0.0
        assert metrics.mean_brier_score == 0.25


# ─── 5. FastAPI Microservice Endpoints ─────────────────────────────────────────

class TestKronosMicroserviceEndpoints:
    """Verify HTTP endpoints exposed by kronos/service.py."""

    @pytest.fixture
    def client(self) -> TestClient:
        return TestClient(kronos_service_app)

    def test_get_health(self, client: TestClient) -> None:
        resp = client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert data["service"] == "kronos"
        assert data["model_id"] == "NeoQuasar/Kronos-mini"
        assert data["model_revision"] == "v1.0.0"
        assert data["trust_remote_code"] is False

    def test_post_predict_valid_request(
        self, client: TestClient, sample_candles: list[dict[str, Any]]
    ) -> None:
        payload = {
            "symbol": "TCS",
            "cycle_id": "cycle_test_42",
            "candles": sample_candles,
            "save_to_db": False,  # Unit test mode without DB
        }
        resp = client.post("/predict", json=payload)
        assert resp.status_code == 200
        data = resp.json()
        assert data["symbol"] == "TCS"
        assert data["cycle_id"] == "cycle_test_42"
        assert data["direction"] in ("BUY", "SELL", "HOLD")
        assert 0.0 <= data["confidence"] <= 1.0

    def test_get_accuracy_endpoint(self, client: TestClient) -> None:
        resp = client.get("/accuracy")
        assert resp.status_code == 200
        data = resp.json()
        assert "win_rate" in data
        assert "mean_brier_score" in data
        assert "directional_accuracy" in data


# ─── 6. Core KronosClient & Clean Disable ──────────────────────────────────────

class TestCoreKronosClient:
    """Verify KronosClient behaves cleanly when disabled and handles failures."""

    def test_clean_disable_returns_none_instantly(
        self, sample_candles: list[dict[str, Any]]
    ) -> None:
        """When KRONOS_ENABLED is False, no prediction is made and None is returned."""
        client = KronosClient(
            service_url="http://invalid-host-that-does-not-exist:9999",
            enabled=False,
        )
        assert client.is_enabled is False

        pred = client.get_prediction("RELIANCE", "cycle_01", sample_candles)
        assert pred is None

    def test_enabled_fallback_in_process_inference(
        self, sample_candles: list[dict[str, Any]]
    ) -> None:
        """When enabled, an unreachable microservice falls back cleanly to in-process inference."""
        client = KronosClient(
            service_url="http://127.0.0.1:59999",  # Unused port
            timeout_seconds=0.2,
            enabled=True,
        )
        assert client.is_enabled is True

        # Should fall back in-process rather than crashing
        pred = client.get_prediction(
            symbol="SBIN",
            cycle_id="cycle_fallback_test",
            candles=sample_candles,
            fallback_in_process=True,
        )
        assert pred is not None
        assert pred["symbol"] == "SBIN"
        assert pred["direction"] in ("BUY", "SELL", "HOLD")
        assert 0.0 <= pred["confidence"] <= 1.0

    def test_get_accuracy_metrics_does_not_raise(self) -> None:
        client = KronosClient()
        metrics = client.get_accuracy_metrics()
        assert isinstance(metrics, dict)
        assert "directional_accuracy" in metrics
        assert "mean_brier_score" in metrics

    def test_kronos_circuit_breaker_health_and_failed_call(self) -> None:
        """Item 8: Verify is_healthy flips to False upon failed call, and circuit breaker opens after N failures."""
        import time
        client = KronosClient(service_url="http://invalid-kronos-host:9999", timeout_seconds=0.1)
        assert client.is_healthy is True
        assert client.is_circuit_open() is False

        # 1. First failed call: is_healthy flips to False immediately
        res = client.get_health()
        assert res is None
        assert client.is_healthy is False
        assert client._consecutive_failures == 1
        assert client.is_circuit_open() is False

        # 2. Trip circuit breaker with threshold failures
        for _ in range(client.failure_threshold - 1):
            client.record_failure()

        assert client.is_circuit_open() is True
        assert client.is_healthy is False

        # 3. When circuit is open, HTTP call is skipped immediately (0 latency, None result)
        t0 = time.time()
        pred = client.get_prediction("INFY", "c1", candles=[])
        assert pred is None
        assert (time.time() - t0) < 0.05

    def test_kronos_failed_call_cannot_be_both_healthy_and_true(self) -> None:
        """Item 7: Fix & verify that a failed HTTP call cannot yield result=True with is_healthy=True."""
        # enabled=True overrides settings.KRONOS_ENABLED (which may be False in test env)
        # failure_threshold=1 so a single HTTP failure trips is_healthy=False immediately
        client = KronosClient(service_url="http://invalid-kronos-host:9999", timeout_seconds=0.1, enabled=True)
        client.failure_threshold = 1
        assert client.is_healthy is True

        # When remote HTTP fails without fallback, result is None and is_healthy is False
        pred = client.get_prediction("INFY", "c1", candles=[], fallback_in_process=False)
        assert pred is None, "Failed remote call without fallback must return None, not True/truthy"
        assert client.is_healthy is False, "After failed call, is_healthy must be False"
        assert client._consecutive_failures == 1


# ─── 7. Dashboard API Endpoints Integration ────────────────────────────────────

class TestKronosDashboardAPI:
    """Verify Dashboard routes for Kronos status and accuracy."""

    def test_dashboard_kronos_status_and_accuracy(self, client_authenticated: TestClient) -> None:
        # 1. Status endpoint
        status_resp = client_authenticated.get("/api/kronos/status")
        assert status_resp.status_code == 200
        status_data = status_resp.json()
        assert "enabled" in status_data
        assert "service_online" in status_data
        assert "service_url" in status_data

        # 2. Accuracy endpoint
        acc_resp = client_authenticated.get("/api/kronos/accuracy")
        assert acc_resp.status_code == 200
        acc_data = acc_resp.json()
        assert "win_rate" in acc_data
        assert "directional_accuracy" in acc_data
        assert "mean_brier_score" in acc_data
