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
    symbol: str | None = None  # symbol if scoped to a specific symbol, or None for universe

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "RegimeSnapshot":
        return cls(
            ts=d["ts"],
            regime_label=d["regime_label"],
            volatility_regime=d["volatility_regime"],
            trend_regime=d["trend_regime"],
            metrics=d.get("metrics", {}),
            symbol=d.get("symbol"),
        )


# ── Regime classifier ─────────────────────────────────────────────────────────

@dataclass
class _DebounceState:
    confirmed_regime: str
    candidate_regime: str | None = None
    candidate_count: int = 0
    last_switch_ts: float = 0.0


class RegimeClassifier:
    """
    Classifies market regime from a list of TechnicalSnapshot objects with debouncing.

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

    def __init__(
        self,
        debounce_n: int = 3,
        min_dwell_s: float = 0.0,
    ) -> None:
        self.debounce_n = max(1, debounce_n)
        self.min_dwell_s = max(0.0, min_dwell_s)
        self._debounce_states: dict[str | None, _DebounceState] = {}

    def reset_debounce(self, symbol: str | None = None) -> None:
        """Reset debounce state for a specific symbol or all symbols."""
        if symbol is not None:
            self._debounce_states.pop(symbol, None)
        else:
            self._debounce_states.clear()

    def classify(
        self,
        snapshots: list[TechnicalSnapshot],
        symbol: str | None = None,
    ) -> RegimeSnapshot:
        """
        Derive regime from snapshots with debouncing and symbol attribution.

        Args:
            snapshots: List of TechnicalSnapshot.
            symbol: Optional symbol identifier (inferred from snapshot if 1 item).

        Returns:
            RegimeSnapshot with regime classification.
        """
        if not snapshots:
            raise ValueError("classify: no snapshots provided")

        if symbol is None and len(snapshots) == 1:
            symbol = getattr(snapshots[0], "symbol", None)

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
            raw_label = "RISK_OFF"
        elif vol_regime == "HIGH_VOL":
            raw_label = "HIGH_VOLATILITY"
        elif trend_regime == "TRENDING_UP":
            raw_label = "BULLISH_TREND"
        elif trend_regime == "TRENDING_DOWN":
            raw_label = "BEARISH_TREND"
        else:
            raw_label = "CHOPPY_RANGE"

        # ── Debounce Logic ──────────────────────────────────────────────────
        now_ts = datetime.now(timezone.utc).timestamp()
        key = symbol
        state = self._debounce_states.get(key)

        if state is None or self.debounce_n <= 1:
            # First observation or debounce disabled
            confirmed_label = raw_label
            self._debounce_states[key] = _DebounceState(
                confirmed_regime=confirmed_label,
                candidate_regime=None,
                candidate_count=0,
                last_switch_ts=now_ts,
            )
        else:
            if raw_label == state.confirmed_regime:
                state.candidate_regime = None
                state.candidate_count = 0
                confirmed_label = state.confirmed_regime
            else:
                if raw_label == state.candidate_regime:
                    state.candidate_count += 1
                else:
                    state.candidate_regime = raw_label
                    state.candidate_count = 1

                dwell_elapsed = (now_ts - state.last_switch_ts) >= self.min_dwell_s
                if state.candidate_count >= self.debounce_n and dwell_elapsed:
                    state.confirmed_regime = state.candidate_regime
                    state.candidate_regime = None
                    state.candidate_count = 0
                    state.last_switch_ts = now_ts
                    confirmed_label = state.confirmed_regime
                else:
                    confirmed_label = state.confirmed_regime

        candidate_regime = self._debounce_states[key].candidate_regime
        candidate_count = self._debounce_states[key].candidate_count

        metrics = {
            "avg_atr_pct": round(avg_atr_pct, 4),
            "universe_size": n,
            "bullish_count": bullish_count,
            "bearish_count": bearish_count,
            "bullish_pct": round(bullish_count / n * 100, 1),
            "bearish_pct": round(bearish_count / n * 100, 1),
            "symbol": symbol,
            "raw_regime_label": raw_label,
            "debounced": confirmed_label != raw_label,
            "debounce_n": self.debounce_n,
            "candidate_regime": candidate_regime,
            "candidate_count": candidate_count,
        }

        snap = RegimeSnapshot(
            ts=datetime.now(timezone.utc).isoformat(),
            regime_label=confirmed_label,
            volatility_regime=vol_regime,
            trend_regime=trend_regime,
            metrics=metrics,
            symbol=symbol,
        )

        extra_dict: dict[str, Any] = {}
        if symbol:
            extra_dict["symbol"] = symbol

        if confirmed_label != raw_label:
            logger.info(
                "Regime classified: symbol=%s label=%s (raw=%s debouncing %d/%d) vol=%s trend=%s atr_pct=%.2f",
                symbol or "UNIVERSE",
                confirmed_label,
                raw_label,
                candidate_count,
                self.debounce_n,
                vol_regime,
                trend_regime,
                avg_atr_pct,
                extra=extra_dict,
            )
        else:
            logger.info(
                "Regime classified: symbol=%s label=%s vol=%s trend=%s atr_pct=%.2f",
                symbol or "UNIVERSE",
                confirmed_label,
                vol_regime,
                trend_regime,
                avg_atr_pct,
                extra=extra_dict,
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
