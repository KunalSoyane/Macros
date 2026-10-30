"""
macros/kronos/service.py — FastAPI microservice for Kronos ML prediction signal.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import logging
from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from core.data.db import get_db_session
from core.data.models import Prediction
from kronos.accuracy import KronosAccuracyTracker
from kronos.config import KronosConfig, get_kronos_config
from kronos.model import KronosModel
from kronos.predictor import KronosPredictor

logger = logging.getLogger("kronos.service")

# Global instances initialized on startup
config = get_kronos_config()
model: KronosModel | None = None
predictor: KronosPredictor | None = None
accuracy_tracker: KronosAccuracyTracker | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global model, predictor, accuracy_tracker
    logger.info("Initializing Kronos inference engine...")
    model = KronosModel(config)
    predictor = KronosPredictor(model=model, config=config)
    accuracy_tracker = KronosAccuracyTracker()
    yield
    logger.info("Shutting down Kronos inference engine.")


app = FastAPI(
    title="Macros Kronos ML Signal Service",
    description="Prediction-only ML inference microservice for market regimes & directional signals",
    version="1.0.0",
    lifespan=lifespan,
)


class PredictRequest(BaseModel):
    symbol: str = Field(..., description="Instrument symbol (e.g. INFY, BTC-USDT).")
    cycle_id: str = Field(..., description="Current 5-minute decision cycle ID.")
    candles: list[dict[str, Any]] = Field(
        default_factory=list,
        description="Historical OHLCV candle sequence.",
    )
    save_to_db: bool = Field(
        default=True,
        description="Whether to persist the prediction to the predictions table.",
    )


@app.get("/health")
def health() -> dict[str, Any]:
    """Health check and model status inspection."""
    loaded = model is not None and model.is_loaded
    fallback = model is not None and model.is_fallback
    return {
        "status": "ok",
        "service": "kronos",
        "model_id": config.model_id,
        "model_revision": config.model_revision,
        "trust_remote_code": config.trust_remote_code,
        "is_loaded": loaded,
        "is_fallback": fallback,
        "threads": config.num_cpu_threads,
        "max_seq_len": config.max_sequence_length,
    }


@app.post("/predict")
def predict(req: PredictRequest) -> dict[str, Any]:
    """Generate directional prediction signal for candidate symbol."""
    if predictor is None:
        # Fallback inline initialization if called without lifespan (e.g. TestClient)
        _m = KronosModel(config)
        _p = KronosPredictor(model=_m, config=config)
    else:
        _p = predictor

    result = _p.predict_symbol(
        symbol=req.symbol,
        cycle_id=req.cycle_id,
        candles=req.candles,
    )

    pred_id = None
    if req.save_to_db:
        try:
            with get_db_session() as session:
                entry = Prediction(
                    cycle_id=result.cycle_id,
                    symbol=result.symbol,
                    strategy_name="kronos_mini",
                    predicted_confidence=result.confidence,
                    predicted_direction=result.direction,
                    created_at=result.created_at,
                )
                session.add(entry)
                session.flush()
                pred_id = entry.id
        except Exception as exc:
            logger.warning("Could not persist Kronos prediction to DB: %s", exc)

    data = result.to_dict()
    data["prediction_id"] = pred_id
    return data


@app.get("/accuracy")
def accuracy(limit: int = 500) -> dict[str, Any]:
    """Retrieve empirical accuracy and Brier calibration score metrics."""
    tracker = accuracy_tracker or KronosAccuracyTracker()
    metrics = tracker.fetch_and_evaluate(limit=limit)
    return metrics.to_dict()


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("kronos.service:app", host="0.0.0.0", port=config.port, log_level="info")
