"""
macros/kronos/model.py — Official Kronos Model Loader & Inference Engine.

Integrates Tsinghua / NeoQuasar Kronos architecture:
  - Tokenizer: NeoQuasar/Kronos-Tokenizer-2k (2048 context length)
  - Model: NeoQuasar/Kronos-mini (4.1M parameters)
  - Engine: KronosPredictor autoregressive multi-step OHLCV forecaster

SECURITY GATES:
- Weights fetched from pinned official repo & revision only.
- trust_remote_code is strictly False. Attempting to set trust_remote_code=True raises SecurityViolation.
- CPU inference thread count capped to prevent resource exhaustion.
- Container isolation: zero broker credentials present in kronos package.
- Graceful mathematical fallback when offline or in lightweight test environments.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
from typing import Any

from kronos.config import KronosConfig, get_kronos_config

logger = logging.getLogger(__name__)


class SecurityViolation(Exception):
    """Raised when a security gate constraint is breached."""

    pass


class KronosModel:
    """
    Kronos Transformer prediction model wrapper.
    Loads official pinned weights from Hugging Face or operates in fallback mode.
    """

    def __init__(self, config: KronosConfig | None = None) -> None:
        self.config = config or get_kronos_config()

        # Gate 1: Check trust_remote_code
        if self.config.trust_remote_code:
            raise SecurityViolation(
                "Security Gate Violation: trust_remote_code must not be True in Macros."
            )

        self.model_id = self.config.model_id
        self.revision = self.config.model_revision
        self.tokenizer_id = self.config.tokenizer_id
        self.tokenizer_revision = self.config.tokenizer_revision
        self.is_loaded = False
        self.is_fallback = False
        self._model: Any = None
        self._tokenizer: Any = None
        self._predictor: Any = None

        self._initialize()

    def _initialize(self) -> None:
        """Attempt to load official Kronos model and tokenizer, or switch to fallback mode."""
        try:
            import torch
            from kronos.arch import Kronos, KronosPredictor as ArchKronosPredictor, KronosTokenizer

            torch.set_num_threads(self.config.num_cpu_threads)

            logger.info(
                "Loading official Kronos model from %s and tokenizer from %s with trust_remote_code=False",
                self.model_id,
                self.tokenizer_id,
            )

            # Load official Kronos tokenizer and model
            self._tokenizer = KronosTokenizer.from_pretrained(
                self.tokenizer_id,
                revision=self.tokenizer_revision,
            )
            self._model = Kronos.from_pretrained(
                self.model_id,
                revision=self.revision,
            )
            self._model.eval()

            # Initialize Kronos autoregressive predictor
            self._predictor = ArchKronosPredictor(
                model=self._model,
                tokenizer=self._tokenizer,
                device="cpu",
                max_context=min(512, self.config.max_sequence_length * 4),
            )
            self.is_loaded = True
            logger.info("Official Kronos Transformer weights successfully loaded.")

        except Exception as exc:
            # Fallback mode: offline, weights not downloaded, or PyTorch not available
            logger.warning(
                "Kronos live model weights unavailable (%s). Operating in statistical fallback mode.",
                exc,
            )
            self.is_fallback = True
            self.is_loaded = True

    def predict_candles(
        self, candles: list[dict[str, Any]], pred_len: int = 6
    ) -> tuple[str, float, float]:
        """
        Run forward inference using official Kronos autoregressive trajectory forecasting.
        Computes expected return between future predicted close and current close.
        Returns:
            (direction: "BUY" | "SELL" | "HOLD", confidence: float, expected_return_pct: float)
        """
        if not self.is_loaded:
            raise RuntimeError("KronosModel is not initialized.")

        if not candles or len(candles) < 5 or self.is_fallback or self._predictor is None:
            features = [float(c.get("close") or c.get("c") or 0.0) for c in candles]
            return self._fallback_infer(features)

        try:
            import pandas as pd

            rows: list[dict[str, float]] = []
            timestamps: list[datetime] = []
            base_time = datetime.now(timezone.utc) - timedelta(minutes=len(candles) * 5)

            for i, c in enumerate(candles):
                c_close = float(c.get("close") or c.get("c") or 1.0)
                c_open = float(c.get("open") or c.get("o") or c_close)
                c_high = float(c.get("high") or c.get("h") or max(c_open, c_close))
                c_low = float(c.get("low") or c.get("l") or min(c_open, c_close))
                c_vol = float(c.get("volume") or c.get("v") or 100.0)
                ts = c.get("timestamp") or (base_time + timedelta(minutes=i * 5))
                rows.append({
                    "open": c_open,
                    "high": c_high,
                    "low": c_low,
                    "close": c_close,
                    "volume": c_vol,
                    "amount": c_vol * c_close,
                })
                timestamps.append(pd.to_datetime(ts))

            df = pd.DataFrame(rows)
            x_timestamp = pd.DatetimeIndex(timestamps)
            last_ts = timestamps[-1]
            future_timestamps = pd.DatetimeIndex([
                last_ts + timedelta(minutes=(step + 1) * 5) for step in range(pred_len)
            ])

            pred_df = self._predictor.predict(
                df,
                x_timestamp,
                future_timestamps,
                pred_len=pred_len,
                verbose=False,
            )

            current_close = rows[-1]["close"]
            pred_close = float(pred_df["close"].iloc[-1])
            exp_ret = ((pred_close - current_close) / current_close) * 100.0

            # Directional classification and confidence calibration
            threshold_pct = 0.15
            if exp_ret >= threshold_pct:
                direction = "BUY"
                confidence = min(0.95, 0.5 + abs(exp_ret) / 2.0)
            elif exp_ret <= -threshold_pct:
                direction = "SELL"
                confidence = min(0.95, 0.5 + abs(exp_ret) / 2.0)
            else:
                direction = "HOLD"
                confidence = max(0.5, 1.0 - abs(exp_ret))

            return direction, round(float(confidence), 4), round(float(exp_ret), 4)

        except Exception as exc:
            logger.error("Error during KronosPredictor inference, falling back: %s", exc)
            features = [float(c.get("close") or c.get("c") or 0.0) for c in candles]
            return self._fallback_infer(features)

    def predict(self, feature_vector: list[float]) -> tuple[str, float, float]:
        """
        Run forward inference on feature vector.
        Maintains backward compatibility with vectorized calls.
        Returns:
            (predicted_direction, confidence, expected_return_pct)
        """
        if not self.is_loaded:
            raise RuntimeError("KronosModel is not initialized.")

        return self._fallback_infer(feature_vector)

    def _fallback_infer(self, features: list[float]) -> tuple[str, float, float]:
        """
        Deterministic, bounded mathematical inference fallback for testing / offline mode.
        Computes momentum and normalized gradient across features.
        """
        if not features:
            return "HOLD", 0.5, 0.0

        n = len(features)
        slope = (features[-1] - features[0]) / max(1, n - 1)

        # Sigmoid activation on slope
        scaled_slope = max(-5.0, min(5.0, slope * 10.0))
        prob_buy = 1.0 / (1.0 + math.exp(-scaled_slope))

        if prob_buy >= 0.55:
            direction = "BUY"
            confidence = prob_buy
            exp_ret = (prob_buy - 0.5) * 2.0
        elif prob_buy <= 0.45:
            direction = "SELL"
            confidence = 1.0 - prob_buy
            exp_ret = -(0.5 - prob_buy) * 2.0
        else:
            direction = "HOLD"
            confidence = 1.0 - abs(prob_buy - 0.5) * 2.0
            exp_ret = 0.0

        return direction, round(float(confidence), 4), round(float(exp_ret), 4)
