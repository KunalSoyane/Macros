"""
macros/kronos/predictor.py — Candle Feature Engineering & Prediction Generator.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from typing import Any

from kronos.config import KronosConfig, get_kronos_config
from kronos.model import KronosModel

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class KronosPredictionResult:
    """Immutable prediction signal output produced by Kronos."""

    symbol: str
    cycle_id: str
    direction: str  # "BUY", "SELL", or "HOLD"
    confidence: float  # [0.0, 1.0]
    expected_return_pct: float
    model_id: str
    model_revision: str
    is_fallback: bool
    created_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "cycle_id": self.cycle_id,
            "direction": self.direction,
            "confidence": self.confidence,
            "expected_return_pct": self.expected_return_pct,
            "model_id": self.model_id,
            "model_revision": self.model_revision,
            "is_fallback": self.is_fallback,
            "created_at": self.created_at.isoformat(),
        }


class KronosPredictor:
    """
    Transforms market candle sequences into standardized ML features
    and queries the underlying KronosModel.
    """

    def __init__(
        self,
        model: KronosModel | None = None,
        config: KronosConfig | None = None,
    ) -> None:
        self.config = config or get_kronos_config()
        self.model = model or KronosModel(self.config)

    def extract_features(self, candles: list[dict[str, Any]]) -> list[float]:
        """
        Extract normalized time-series features from raw candle dictionaries.
        Expected candle keys: open, high, low, close, volume (or O, H, L, C, V).
        """
        if not candles:
            return [0.0] * self.config.max_sequence_length

        # Take at most max_sequence_length recent candles
        recent = candles[-self.config.max_sequence_length :]

        features: list[float] = []
        volumes: list[float] = []

        for c in recent:
            close_p = float(c.get("close") or c.get("c") or 1.0)
            open_p = float(c.get("open") or c.get("o") or close_p)
            high_p = float(c.get("high") or c.get("h") or max(close_p, open_p))
            low_p = float(c.get("low") or c.get("l") or min(close_p, open_p))
            vol = float(c.get("volume") or c.get("v") or 1.0)

            # Intra-bar return
            ret = (close_p - open_p) / open_p if open_p > 0 else 0.0
            # Normalized spread
            spread = (high_p - low_p) / close_p if close_p > 0 else 0.0

            features.append(round(ret, 5))
            features.append(round(spread, 5))
            volumes.append(vol)

        # Normalize volume
        avg_vol = sum(volumes) / max(1, len(volumes))
        for v in volumes:
            norm_vol = (v / avg_vol) - 1.0 if avg_vol > 0 else 0.0
            features.append(round(max(-3.0, min(3.0, norm_vol)), 4))

        # Pad or truncate to fixed length
        target_len = self.config.max_sequence_length
        if len(features) < target_len:
            features = [0.0] * (target_len - len(features)) + features
        else:
            features = features[-target_len:]

        return features

    def predict_symbol(
        self,
        symbol: str,
        cycle_id: str,
        candles: list[dict[str, Any]],
    ) -> KronosPredictionResult:
        """
        Generate directional prediction for a given symbol and cycle.
        Leverages official Kronos multi-step autoregressive model or statistical fallback.
        """
        if hasattr(self.model, "predict_candles") and not getattr(self.model, "is_fallback", True):
            direction, confidence, exp_ret = self.model.predict_candles(candles)
        else:
            features = self.extract_features(candles)
            direction, confidence, exp_ret = self.model.predict(features)

        now = datetime.now(timezone.utc)
        return KronosPredictionResult(
            symbol=symbol,
            cycle_id=cycle_id,
            direction=direction,
            confidence=confidence,
            expected_return_pct=exp_ret,
            model_id=self.model.model_id,
            model_revision=self.model.revision,
            is_fallback=self.model.is_fallback,
            created_at=now,
        )
