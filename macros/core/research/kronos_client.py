"""
core/research/kronos_client.py — Safe HTTP & In-Process Client for Kronos Model Signals.

SECURITY CONTROLS:
- Clean disablement: when settings.KRONOS_ENABLED is False, queries return None with 0ms latency.
- Fail-safe fallback: connection timeouts or HTTP errors never crash the calling cycle or trade pipeline.
- Prediction-only: returns directional signal, confidence, and expected return; never touches orders.
"""

from __future__ import annotations

import logging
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
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.get(f"{self.service_url}/health")
                if resp.status_code == 200:
                    return resp.json()
        except Exception as exc:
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
        If service is reachable: returns HTTP JSON response.
        If service is unreachable and fallback_in_process is True: generates signal in-process.
        """
        if not self.is_enabled:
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
                    return resp.json()
        except Exception as exc:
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
