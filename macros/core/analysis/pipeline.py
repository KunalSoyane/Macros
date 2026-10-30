"""
core/analysis/pipeline.py — Analysis pipeline orchestrator.

Coordinates the full Phase 3 analysis cycle:

  Data fetch (candles from Redis / Postgres)
       ↓
  Staleness validation (per symbol)
       ↓
  Technical indicators (TechnicalSnapshot per symbol)
       ↓
  Regime classification (RegimeClassifier → RegimeSnapshot)
       ↓
  Sector ranking        (SectorRanker → SectorRanking, every SECTOR_REEVAL_MIN)
       ↓
  Symbol screening      (SymbolScreener → ScreenerResult)
       ↓
  Dashboard-ready JSON  (PipelineOutput)

The sector re-evaluation interval is read from settings.SECTOR_REEVAL_MIN
so the user can change it to any value between 1 and 1440 minutes via config.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from config import settings
from core.analysis.indicators import TechnicalSnapshot, compute_snapshot
from core.analysis.regime import RegimeClassifier, RegimeSnapshot
from core.analysis.screener import ScreenerResult, SymbolScreener
from core.analysis.sector import SectorRanker, SectorRanking

if TYPE_CHECKING:
    import redis

logger = logging.getLogger(__name__)

PIPELINE_OUTPUT_KEY = "analysis:pipeline:latest"


# ── Output schema ─────────────────────────────────────────────────────────────

@dataclass
class PipelineOutput:
    """Dashboard-ready JSON bundle produced by one pipeline run."""
    ts: str
    regime: dict
    sector: dict
    shortlist: list[dict]
    rejected: list[dict]
    cycle_ms: int           # time taken to run the pipeline in ms

    def to_dict(self) -> dict:
        return {
            "ts": self.ts,
            "regime": self.regime,
            "sector": self.sector,
            "shortlist": self.shortlist,
            "rejected": self.rejected,
            "cycle_ms": self.cycle_ms,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), default=str)


# ── Pipeline ──────────────────────────────────────────────────────────────────

class AnalysisPipeline:
    """
    Stateless pipeline runner.  Instantiate once and call ``run()`` per cycle.

    sector_reeval_min is read from settings.SECTOR_REEVAL_MIN so it can be
    changed at any time via the .env file without touching code.
    """

    def __init__(self) -> None:
        self._regime_classifier = RegimeClassifier()
        self._sector_ranker = SectorRanker()
        self._screener = SymbolScreener(
            top_n=settings.SCAN_TOP_N,
            stale_threshold_bars=2,
            interval_seconds=settings.CYCLE_SECONDS,
        )

    @property
    def sector_reeval_min(self) -> int:
        """Live read from settings so runtime changes via env take effect."""
        return settings.SECTOR_REEVAL_MIN

    def run(
        self,
        candle_data: dict[str, dict],
        available_cash: float,
        redis_client: "redis.Redis",
        force_sector_reeval: bool = False,
        persist: bool = True,
    ) -> PipelineOutput:
        """
        Run one full analysis cycle.

        Args:
            candle_data:         {symbol: {highs, lows, closes, volumes, last_candle_ts, return_pct, avg_volume, price}}
            available_cash:      current available cash in INR
            redis_client:        active Redis connection
            force_sector_reeval: bypass cache and force a fresh sector ranking
            persist:             write regime + sector to Postgres

        Returns:
            PipelineOutput ready for dashboard JSON endpoint.
        """
        import time
        t0 = time.monotonic()
        now = datetime.now(timezone.utc)

        # ── 1. Compute technical snapshots ───────────────────────────────────
        snapshots: list[TechnicalSnapshot] = []
        snapshot_errors: list[str] = []

        for symbol, data in candle_data.items():
            try:
                snap = compute_snapshot(
                    symbol=symbol,
                    highs=data["highs"],
                    lows=data["lows"],
                    closes=data["closes"],
                    volumes=data["volumes"],
                )
                snapshots.append(snap)
            except Exception as exc:
                logger.warning("compute_snapshot failed for %r: %s", symbol, exc)
                snapshot_errors.append(symbol)

        if not snapshots:
            raise RuntimeError("Pipeline: all symbols failed indicator computation")

        # ── 2. Regime classification ─────────────────────────────────────────
        regime_snap: RegimeSnapshot = self._regime_classifier.classify(snapshots)
        self._regime_classifier.cache_regime(regime_snap, redis_client)
        if persist:
            try:
                self._regime_classifier.persist_regime(regime_snap)
            except Exception as exc:
                logger.error("Failed to persist regime: %s", exc)

        # ── 3. Sector ranking (cache-aware, respects SECTOR_REEVAL_MIN) ──────
        cached_ranking = None if force_sector_reeval else self._sector_ranker.get_cached_ranking(redis_client)

        if cached_ranking is not None:
            logger.debug(
                "Using cached sector ranking (expires in TTL s), reeval_min=%d",
                self.sector_reeval_min,
            )
            sector_ranking: SectorRanking = cached_ranking
        else:
            logger.info("Sector re-evaluation triggered (SECTOR_REEVAL_MIN=%d)", self.sector_reeval_min)
            allowed_sectors = self._sector_ranker.allowed_sectors_from_db()

            symbol_metrics = {
                sym: {
                    "sector": candle_data[sym].get("sector", ""),
                    "return_pct": candle_data[sym].get("return_pct", 0.0),
                    "volume": candle_data[sym].get("volume", 0.0),
                    "avg_volume": candle_data[sym].get("avg_volume", 0.0),
                }
                for sym in candle_data
            }

            sector_ranking = self._sector_ranker.rank(
                symbol_metrics=symbol_metrics,
                allowed_sectors=allowed_sectors,
                regime_label=regime_snap.regime_label,
                reeval_interval_min=self.sector_reeval_min,
            )
            ttl_s = self.sector_reeval_min * 60
            self._sector_ranker.cache_ranking(sector_ranking, redis_client, ttl_s=ttl_s)
            if persist:
                try:
                    self._sector_ranker.persist_ranking(sector_ranking)
                except Exception as exc:
                    logger.error("Failed to persist sector ranking: %s", exc)

        # ── 4. Symbol screening ──────────────────────────────────────────────
        whitelist = self._screener.instruments_whitelist_from_db(
            sector=sector_ranking.chosen_sector
        )

        candidates = [
            {
                "symbol": sym,
                "price": data.get("price", data["closes"][-1] if data.get("closes") else 0.0),
                "last_candle_ts": data.get("last_candle_ts"),
                "volume": data.get("volume", 0.0),
                "avg_volume": data.get("avg_volume", 0.0),
                "return_pct": data.get("return_pct", 0.0),
            }
            for sym, data in candle_data.items()
            if candle_data[sym].get("sector", "") == sector_ranking.chosen_sector
        ]

        screener_result: ScreenerResult = self._screener.screen(
            candidates=candidates,
            instruments_whitelist=whitelist,
            available_cash=available_cash,
            max_leverage=settings.MAX_LEVERAGE,
            chosen_sector=sector_ranking.chosen_sector,
        )

        cycle_ms = int((time.monotonic() - t0) * 1000)

        output = PipelineOutput(
            ts=now.isoformat(),
            regime={
                "label": regime_snap.regime_label,
                "volatility": regime_snap.volatility_regime,
                "trend": regime_snap.trend_regime,
                "metrics": regime_snap.metrics,
            },
            sector={
                "chosen_sector": sector_ranking.chosen_sector,
                "bias": sector_ranking.chosen_bias,
                "reeval_interval_min": sector_ranking.reeval_interval_min,
                "next_reeval_ts": sector_ranking.next_reeval_ts,
                "rankings": [e.__dict__ for e in sector_ranking.entries],
            },
            shortlist=[s.__dict__ for s in screener_result.shortlist],
            rejected=[r.__dict__ for r in screener_result.rejected],
            cycle_ms=cycle_ms,
        )

        # Cache pipeline output for dashboard
        redis_client.set(
            PIPELINE_OUTPUT_KEY,
            output.to_json(),
            ex=settings.CYCLE_SECONDS + 60,
        )

        logger.info(
            "Pipeline complete: regime=%s sector=%s shortlist=%d rejected=%d cycle_ms=%d",
            regime_snap.regime_label,
            sector_ranking.chosen_sector,
            len(screener_result.shortlist),
            len(screener_result.rejected),
            cycle_ms,
        )
        return output
