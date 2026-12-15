"""
core/research/kronos_client.py — Safe HTTP & In-Process Client for Kronos Model Signals.

SECURITY CONTROLS:
- Clean disablement: when settings.KRONOS_ENABLED is False, queries return None with 0ms latency.
- Fail-safe fallback: connection timeouts or HTTP errors never crash the calling cycle or trade pipeline.
- Prediction-only: returns directional signal, confidence, and expected return; never touches orders.
"""

from __future__ import annotations

import logging
import time
from typing import Any
import httpx

from config import settings
from kronos.accuracy import KronosAccuracyTracker
from kronos.predictor import KronosPredictor

logger = logging.getLogger(__name__)


class KronosClient:
    """
    Client used by core analysis and research pipelines to retrieve
    directional advisory signals from Kronos.
    """

    def __init__(
        self,
        service_url: str | None = None,
        timeout_seconds: float = 2.0,
        enabled: bool | None = None,
    ) -> None:
        self.service_url = (service_url or settings.KRONOS_SERVICE_URL).rstrip("/")
        self.timeout = timeout_seconds
        self._enabled = enabled
        self._local_predictor: KronosPredictor | None = None
        self.failure_threshold: int = int(getattr(settings, "KRONOS_CIRCUIT_FAILURE_THRESHOLD", 3))
        self.cooldown_seconds: float = float(getattr(settings, "KRONOS_CIRCUIT_COOLDOWN_SEC", 300.0))
        self._consecutive_failures: int = 0
        self._circuit_open_until: float = 0.0

    @property
    def is_healthy(self) -> bool:
        """True if circuit breaker is closed and there are no active consecutive failures."""
        return not self.is_circuit_open() and self._consecutive_failures == 0

    def is_circuit_open(self) -> bool:
        """Check if circuit breaker is open (tripped)."""
        return time.time() < self._circuit_open_until

    def record_success(self) -> None:
        """Reset failure counter on successful request."""
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0

    def record_failure(self) -> None:
        """Increment failure counter and trip circuit breaker if threshold is reached."""
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.failure_threshold:
            self._circuit_open_until = time.time() + self.cooldown_seconds
            logger.warning(
                "Kronos circuit breaker OPENED after %d consecutive failures. Skipping HTTP calls for %.1f minutes.",
                self._consecutive_failures,
                self.cooldown_seconds / 60.0,
            )

    @property
    def is_enabled(self) -> bool:
        """Check whether Kronos ML signal is enabled in settings or constructor."""
        if self._enabled is not None:
            return self._enabled
        return bool(settings.KRONOS_ENABLED)

    def get_health(self) -> dict[str, Any] | None:
        """
        Check health of Kronos service.
        Returns health dictionary or None if unreachable.
        """
        if self.is_circuit_open():
            return None
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(f"{self.service_url}/health")
                if resp.status_code == 200:
                    self.record_success()
                    return resp.json()
                else:
                    self.record_failure()
        except Exception as exc:
            self.record_failure()
            logger.debug("Kronos service unreachable at %s: %s", self.service_url, exc)
        return None

    def get_prediction(
        self,
        symbol: str,
        cycle_id: str,
        candles: list[dict[str, Any]],
        fallback_in_process: bool = True,
    ) -> dict[str, Any] | None:
        """
        Retrieve prediction signal for candidate symbol.

        If disabled: returns None immediately.
        If circuit open / unhealthy: skips HTTP call immediately (0 influence).
        If service is reachable: returns HTTP JSON response.
        If service is unreachable and fallback_in_process is True: generates signal in-process.
        """
        if not self.is_enabled:
            return None

        if self.is_circuit_open():
            logger.debug("Kronos circuit breaker is OPEN; skipping HTTP prediction for %s", symbol)
            return None

        # 1. Try microservice HTTP call
        try:
            with httpx.Client(timeout=self.timeout) as client:
                payload = {
                    "symbol": symbol,
                    "cycle_id": cycle_id,
                    "candles": candles,
                    "save_to_db": True,
                }
                resp = client.post(f"{self.service_url}/predict", json=payload)
                if resp.status_code == 200:
                    self.record_success()
                    return resp.json()
                else:
                    self.record_failure()
        except Exception as exc:
            self.record_failure()
            logger.debug("Kronos HTTP predict failed (%s); evaluating fallback.", exc)

        # 2. In-process fallback if enabled
        if fallback_in_process:
            try:
                if self._local_predictor is None:
                    self._local_predictor = KronosPredictor()
                result = self._local_predictor.predict_symbol(
                    symbol=symbol,
                    cycle_id=cycle_id,
                    candles=candles,
                )
                return result.to_dict()
            except Exception as exc:
                logger.warning("Local Kronos fallback inference failed: %s", exc)

        return None

    def get_accuracy_metrics(self) -> dict[str, Any]:
        """
        Retrieve prediction performance and Brier score calibration metrics.
        """
        # Try HTTP endpoint first
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(f"{self.service_url}/accuracy")
                if resp.status_code == 200:
                    return resp.json()
        except Exception:
            pass

        # In-process DB evaluation fallback
        tracker = KronosAccuracyTracker()
        return tracker.fetch_and_evaluate().to_dict()
