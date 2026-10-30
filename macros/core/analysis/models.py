"""
core/analysis/models.py — SQLAlchemy ORM models for Phase 3 analysis tables.

Tables:
  - regime_snapshots  (market regime classification per cycle)
  - sector_scores     (sector ranking per reeval window)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import BigInteger, DateTime, Float, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from core.data.models import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class RegimeSnapshotRow(Base):
    """Persistent record of a market regime classification."""

    __tablename__ = "regime_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    regime_label: Mapped[str] = mapped_column(String(32), nullable=False)
    volatility_regime: Mapped[str] = mapped_column(String(16), nullable=False)
    trend_regime: Mapped[str] = mapped_column(String(16), nullable=False)
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    def __repr__(self) -> str:
        return f"<RegimeSnapshot ts={self.ts} label={self.regime_label!r}>"


class SectorScoreRow(Base):
    """Persistent record of a sector ranking at a given timestamp."""

    __tablename__ = "sector_scores"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    sector: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    bias: Mapped[str] = mapped_column(String(8), nullable=False, default="NEUTRAL")
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    def __repr__(self) -> str:
        return f"<SectorScore ts={self.ts} sector={self.sector!r} rank={self.rank} score={self.score:.2f}>"
