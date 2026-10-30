"""
core/analysis/regime.py — Market regime classifier.

Classifies market conditions into two axes:
  - Volatility: LOW_VOL | NORMAL_VOL | HIGH_VOL
  - Trend:      TRENDING_UP | TRENDING_DOWN | RANGING

Synthesised label:
  BULLISH_TREND, BEARISH_TREND, CHOPPY_RANGE, HIGH_VOLATILITY, RISK_OFF

Usage:
    classifier = RegimeClassifier()
    snapshot = classifier.classify(universe_snapshots)
    # snapshot is a RegimeSnapshot (dataclass)

Results are cached in Redis under key ``regime:latest`` with a short TTL
and also persisted to Postgres ``regime_snapshots``.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from core.analysis.indicators import TechnicalSnapshot

if TYPE_CHECKING:
    import redis

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────

REGIME_REDIS_KEY = "regime:latest"
REGIME_REDIS_TTL_S = 60 * 35   # 35 min — outlasts longest SECTOR_REEVAL_MIN=30


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class RegimeSnapshot:
    ts: str                  # ISO-8601 UTC
    regime_label: str        # BULLISH_TREND | BEARISH_TREND | CHOPPY_RANGE | HIGH_VOLATILITY | RISK_OFF
    volatility_regime: str   # LOW_VOL | NORMAL_VOL | HIGH_VOL
    trend_regime: str        # TRENDING_UP | TRENDING_DOWN | RANGING
    metrics: dict            # raw inputs for audit

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "RegimeSnapshot":
        return cls(**d)


# ── Regime classifier ─────────────────────────────────────────────────────────

class RegimeClassifier:
    """
    Classifies market regime from a list of TechnicalSnapshot objects.

    Volatility thresholds (ATR% of close):
        LOW_VOL:    atr_pct < 0.5%
        HIGH_VOL:   atr_pct > 1.5%
        NORMAL_VOL: otherwise

    Trend classification based on EMA alignment:
        TRENDING_UP:   ema_9 > ema_21 > ema_50 and close > vwap
        TRENDING_DOWN: ema_9 < ema_21 < ema_50 and close < vwap
        RANGING:       otherwise

    Label synthesis:
        HIGH_VOL + TRENDING_DOWN  → RISK_OFF
        HIGH_VOL + (any)          → HIGH_VOLATILITY
        LOW_VOL / NORMAL_VOL + TRENDING_UP   → BULLISH_TREND
        LOW_VOL / NORMAL_VOL + TRENDING_DOWN → BEARISH_TREND
        LOW_VOL / NORMAL_VOL + RANGING       → CHOPPY_RANGE
    """

    # ATR% thresholds
    HIGH_VOL_THRESHOLD: float = 1.5
    LOW_VOL_THRESHOLD: float = 0.5

    # Minimum fraction of universe that must agree for a trend call
    TREND_QUORUM: float = 0.55

    def classify(self, snapshots: list[TechnicalSnapshot]) -> RegimeSnapshot:
        """
        Derive regime from universe-level snapshots.

        Args:
            snapshots: List of TechnicalSnapshot for all tracked symbols.

        Returns:
            RegimeSnapshot with regime classification.
        """
        if not snapshots:
            raise ValueError("classify: no snapshots provided")

        n = len(snapshots)
        avg_atr_pct = sum(s.atr_pct for s in snapshots) / n

        # ── Volatility ──────────────────────────────────────────────────────
        if avg_atr_pct >= self.HIGH_VOL_THRESHOLD:
            vol_regime = "HIGH_VOL"
        elif avg_atr_pct <= self.LOW_VOL_THRESHOLD:
            vol_regime = "LOW_VOL"
        else:
            vol_regime = "NORMAL_VOL"

        # ── Trend (EMA alignment vote across universe) ──────────────────────
        bullish_count = sum(
            1 for s in snapshots
            if s.ema_9 > s.ema_21 > s.ema_50 and s.last_close > s.vwap
        )
        bearish_count = sum(
            1 for s in snapshots
            if s.ema_9 < s.ema_21 < s.ema_50 and s.last_close < s.vwap
        )

        if bullish_count / n >= self.TREND_QUORUM:
            trend_regime = "TRENDING_UP"
        elif bearish_count / n >= self.TREND_QUORUM:
            trend_regime = "TRENDING_DOWN"
        else:
            trend_regime = "RANGING"

        # ── Label synthesis ─────────────────────────────────────────────────
        if vol_regime == "HIGH_VOL" and trend_regime == "TRENDING_DOWN":
            label = "RISK_OFF"
        elif vol_regime == "HIGH_VOL":
            label = "HIGH_VOLATILITY"
        elif trend_regime == "TRENDING_UP":
            label = "BULLISH_TREND"
        elif trend_regime == "TRENDING_DOWN":
            label = "BEARISH_TREND"
        else:
            label = "CHOPPY_RANGE"

        metrics = {
            "avg_atr_pct": round(avg_atr_pct, 4),
            "universe_size": n,
            "bullish_count": bullish_count,
            "bearish_count": bearish_count,
            "bullish_pct": round(bullish_count / n * 100, 1),
            "bearish_pct": round(bearish_count / n * 100, 1),
        }

        snap = RegimeSnapshot(
            ts=datetime.now(timezone.utc).isoformat(),
            regime_label=label,
            volatility_regime=vol_regime,
            trend_regime=trend_regime,
            metrics=metrics,
        )
        logger.info(
            "Regime classified: label=%s vol=%s trend=%s atr_pct=%.2f",
            label, vol_regime, trend_regime, avg_atr_pct,
        )
        return snap

    def cache_regime(self, snap: RegimeSnapshot, redis_client: "redis.Redis") -> None:
        """Cache regime snapshot in Redis."""
        redis_client.set(
            REGIME_REDIS_KEY,
            json.dumps(snap.to_dict()),
            ex=REGIME_REDIS_TTL_S,
        )

    def get_cached_regime(self, redis_client: "redis.Redis") -> RegimeSnapshot | None:
        """Retrieve last cached regime snapshot from Redis (None if missing/expired)."""
        raw = redis_client.get(REGIME_REDIS_KEY)
        if raw is None:
            return None
        return RegimeSnapshot.from_dict(json.loads(raw))

    def persist_regime(self, snap: RegimeSnapshot) -> None:
        """Persist regime snapshot to Postgres regime_snapshots table."""
        from core.data.db import get_db_session
        from core.analysis.models import RegimeSnapshotRow

        with get_db_session() as session:
            row = RegimeSnapshotRow(
                ts=datetime.fromisoformat(snap.ts),
                regime_label=snap.regime_label,
                volatility_regime=snap.volatility_regime,
                trend_regime=snap.trend_regime,
                metrics=snap.metrics,
            )
            session.add(row)
