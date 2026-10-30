"""
macros/kronos/accuracy.py — Accuracy & Brier Score Evaluator for Kronos Signals.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from typing import Any

from sqlalchemy import func, select

from core.data.db import get_db_session
from core.data.models import Prediction

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class KronosAccuracyMetrics:
    """Historical performance and calibration metrics for Kronos predictions."""

    total_predictions: int
    resolved_count: int
    wins: int
    losses: int
    breakevens: int
    win_rate: float
    directional_accuracy: float
    mean_brier_score: float
    total_realized_pnl: float
    updated_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_predictions": self.total_predictions,
            "resolved_count": self.resolved_count,
            "wins": self.wins,
            "losses": self.losses,
            "breakevens": self.breakevens,
            "win_rate": round(self.win_rate, 4),
            "directional_accuracy": round(self.directional_accuracy, 4),
            "mean_brier_score": round(self.mean_brier_score, 4),
            "total_realized_pnl": round(self.total_realized_pnl, 2),
            "updated_at": self.updated_at.isoformat(),
        }


class KronosAccuracyTracker:
    """
    Evaluates empirical accuracy of Kronos predictions stored in the database.
    """

    STRATEGY_NAMES = ("kronos_mini", "kronos", "kronos_transformer")

    @classmethod
    def compute_brier_score(cls, predicted_confidence: float, outcome: str) -> float:
        """
        Compute standard single-forecast Brier score: (p - o)^2
        o = 1.0 if WIN, 0.0 if LOSS, 0.5 if BREAKEVEN.
        Lower is better (0.0 = perfect calibration, 0.25 = uninformative coin toss).
        """
        target = 1.0 if outcome == "WIN" else (0.0 if outcome == "LOSS" else 0.5)
        return round((float(predicted_confidence) - target) ** 2, 4)

    def evaluate_from_records(self, records: list[dict[str, Any]]) -> KronosAccuracyMetrics:
        """
        Pure evaluation logic over in-memory prediction dictionaries.
        """
        now = datetime.now(timezone.utc)
        total = len(records)
        if total == 0:
            return KronosAccuracyMetrics(
                total_predictions=0,
                resolved_count=0,
                wins=0,
                losses=0,
                breakevens=0,
                win_rate=0.0,
                directional_accuracy=0.0,
                mean_brier_score=0.25,
                total_realized_pnl=0.0,
                updated_at=now,
            )

        resolved = [r for r in records if r.get("actual_outcome")]
        resolved_count = len(resolved)

        if resolved_count == 0:
            return KronosAccuracyMetrics(
                total_predictions=total,
                resolved_count=0,
                wins=0,
                losses=0,
                breakevens=0,
                win_rate=0.0,
                directional_accuracy=0.0,
                mean_brier_score=0.25,
                total_realized_pnl=0.0,
                updated_at=now,
            )

        wins = sum(1 for r in resolved if r.get("actual_outcome") == "WIN")
        losses = sum(1 for r in resolved if r.get("actual_outcome") == "LOSS")
        breakevens = sum(1 for r in resolved if r.get("actual_outcome") == "BREAKEVEN")

        win_rate = wins / (wins + losses) if (wins + losses) > 0 else 0.0
        directional_acc = wins / resolved_count

        brier_scores = [
            float(r.get("brier_score"))
            if r.get("brier_score") is not None
            else self.compute_brier_score(
                float(r.get("predicted_confidence", 0.5)),
                str(r.get("actual_outcome", "BREAKEVEN")),
            )
            for r in resolved
        ]
        mean_brier = sum(brier_scores) / len(brier_scores) if brier_scores else 0.25
        total_pnl = sum(float(r.get("realized_pnl") or 0.0) for r in resolved)

        return KronosAccuracyMetrics(
            total_predictions=total,
            resolved_count=resolved_count,
            wins=wins,
            losses=losses,
            breakevens=breakevens,
            win_rate=win_rate,
            directional_accuracy=directional_acc,
            mean_brier_score=mean_brier,
            total_realized_pnl=total_pnl,
            updated_at=now,
        )

    def fetch_and_evaluate(self, limit: int = 500) -> KronosAccuracyMetrics:
        """
        Query database predictions table for recent Kronos signals and calculate metrics.
        """
        now = datetime.now(timezone.utc)
        try:
            with get_db_session() as session:
                stmt = (
                    select(Prediction)
                    .where(Prediction.strategy_name.in_(self.STRATEGY_NAMES))
                    .order_by(Prediction.id.desc())
                    .limit(limit)
                )
                rows = session.scalars(stmt).all()

                records = [
                    {
                        "predicted_confidence": r.predicted_confidence,
                        "predicted_direction": r.predicted_direction,
                        "actual_outcome": r.actual_outcome,
                        "realized_pnl": r.realized_pnl,
                        "brier_score": r.brier_score,
                    }
                    for r in rows
                ]
                return self.evaluate_from_records(records)
        except Exception as exc:
            logger.warning("Could not fetch Kronos predictions from DB (%s), returning defaults.", exc)
            return KronosAccuracyMetrics(
                total_predictions=0,
                resolved_count=0,
                wins=0,
                losses=0,
                breakevens=0,
                win_rate=0.0,
                directional_accuracy=0.0,
                mean_brier_score=0.25,
                total_realized_pnl=0.0,
                updated_at=now,
            )
