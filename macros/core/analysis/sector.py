"""
core/analysis/sector.py — Sector ranker.

Re-evaluates every SECTOR_REEVAL_MIN minutes (configurable; default 30).
Results are cached in Redis under ``sector:ranking:latest``.

Scoring formula for each sector:
  score = 0.5 × avg_return_pct
        + 0.3 × relative_strength   (sector return - universe return)
        + 0.2 × volume_expansion    (0 to 1 normalised)

Bias is determined by the regime_label:
  BULLISH_TREND → LONG
  BEARISH_TREND / RISK_OFF → SHORT
  otherwise → NEUTRAL (only allow exits or skip)

Security:
  All sector names are sourced strictly from the instruments table.
  Any sector string not in that whitelist is silently ignored.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import redis

logger = logging.getLogger(__name__)

SECTOR_RANKING_KEY = "sector:ranking:latest"


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class SectorEntry:
    sector: str
    score: float
    rank: int
    bias: str          # LONG | SHORT | NEUTRAL
    avg_return_pct: float
    relative_strength: float
    volume_expansion: float   # 0-1


@dataclass
class SectorRanking:
    ts: str
    chosen_sector: str
    chosen_bias: str
    reeval_interval_min: int
    next_reeval_ts: str
    entries: list[SectorEntry]
    regime_label: str

    def to_dict(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "SectorRanking":
        entries = [SectorEntry(**e) for e in d.pop("entries")]
        return cls(entries=entries, **d)


# ── Sector ranker ─────────────────────────────────────────────────────────────

class SectorRanker:
    """
    Ranks sectors from a dict of symbol→metrics.

    ``symbol_metrics`` format per symbol:
      {
        "sector": str,
        "return_pct": float,  # recent bar return %
        "volume": float,      # recent volume
        "avg_volume": float,  # 20-bar average volume
      }

    All sector strings are validated against ``allowed_sectors`` (from DB).
    """

    def rank(
        self,
        symbol_metrics: dict[str, dict],
        allowed_sectors: set[str],
        regime_label: str,
        reeval_interval_min: int = 30,
    ) -> SectorRanking:
        """
        Compute sector ranking.

        Args:
            symbol_metrics:       {symbol: {sector, return_pct, volume, avg_volume}}
            allowed_sectors:      whitelist from instruments table
            regime_label:         from RegimeClassifier
            reeval_interval_min:  interval from settings (SECTOR_REEVAL_MIN)

        Returns:
            SectorRanking with sorted entries and chosen sector.
        """
        now = datetime.now(timezone.utc)

        # ── Group by sector (only whitelisted sectors) ───────────────────────
        sector_data: dict[str, list[dict]] = {}
        for symbol, m in symbol_metrics.items():
            sector = m.get("sector", "")
            if sector not in allowed_sectors:
                logger.debug("Skipping unknown sector %r for symbol %r", sector, symbol)
                continue
            sector_data.setdefault(sector, []).append(m)

        if not sector_data:
            raise ValueError("rank: no valid sector data after whitelist filter")

        # ── Universe average return (for relative-strength) ──────────────────
        all_returns = [m["return_pct"] for m in symbol_metrics.values()]
        universe_avg = sum(all_returns) / len(all_returns) if all_returns else 0.0

        # ── Score each sector ────────────────────────────────────────────────
        raw_entries: list[tuple[str, float, float, float, float]] = []
        for sector, members in sector_data.items():
            avg_ret = sum(m["return_pct"] for m in members) / len(members)
            rel_str = avg_ret - universe_avg

            # volume expansion: ratio of today vol vs avg_vol, clipped 0-1
            vol_expansions = []
            for m in members:
                avg_v = m.get("avg_volume", 0.0)
                if avg_v > 0:
                    ratio = min(m.get("volume", 0.0) / avg_v, 2.0) / 2.0
                else:
                    ratio = 0.0
                vol_expansions.append(ratio)
            vol_exp = sum(vol_expansions) / len(vol_expansions) if vol_expansions else 0.0

            score = 0.5 * avg_ret + 0.3 * rel_str + 0.2 * vol_exp
            raw_entries.append((sector, score, avg_ret, rel_str, vol_exp))

        # Sort descending by score
        raw_entries.sort(key=lambda x: x[1], reverse=True)

        # ── Determine bias from regime ────────────────────────────────────────
        def _bias(lbl: str) -> str:
            if lbl == "BULLISH_TREND":
                return "LONG"
            if lbl in ("BEARISH_TREND", "RISK_OFF"):
                return "SHORT"
            return "NEUTRAL"

        global_bias = _bias(regime_label)

        entries = [
            SectorEntry(
                sector=s,
                score=round(score, 4),
                rank=i + 1,
                bias=global_bias,
                avg_return_pct=round(avg_ret, 4),
                relative_strength=round(rel_str, 4),
                volume_expansion=round(vol_exp, 4),
            )
            for i, (s, score, avg_ret, rel_str, vol_exp) in enumerate(raw_entries)
        ]

        chosen = entries[0].sector
        from datetime import timedelta
        next_reeval = (now + timedelta(minutes=reeval_interval_min)).isoformat()

        ranking = SectorRanking(
            ts=now.isoformat(),
            chosen_sector=chosen,
            chosen_bias=global_bias,
            reeval_interval_min=reeval_interval_min,
            next_reeval_ts=next_reeval,
            entries=entries,
            regime_label=regime_label,
        )
        logger.info(
            "Sector ranked: chosen=%s bias=%s score=%.4f entries=%d",
            chosen, global_bias, entries[0].score, len(entries),
        )
        return ranking

    def cache_ranking(self, ranking: SectorRanking, redis_client: "redis.Redis", ttl_seconds: int) -> None:
        """Cache sector ranking in Redis with given TTL."""
        redis_client.set(
            SECTOR_RANKING_KEY,
            json.dumps(ranking.to_dict()),
            ex=ttl_seconds,
        )

    def get_cached_ranking(self, redis_client: "redis.Redis") -> SectorRanking | None:
        """Return cached ranking or None if expired/missing."""
        raw = redis_client.get(SECTOR_RANKING_KEY)
        if raw is None:
            return None
        return SectorRanking.from_dict(json.loads(raw))

    def persist_ranking(self, ranking: SectorRanking) -> None:
        """Write all sector entries to Postgres sector_scores table."""
        from core.data.db import get_db_session
        from core.analysis.models import SectorScoreRow

        ts_dt = datetime.fromisoformat(ranking.ts)
        with get_db_session() as session:
            for entry in ranking.entries:
                row = SectorScoreRow(
                    ts=ts_dt,
                    sector=entry.sector,
                    score=entry.score,
                    rank=entry.rank,
                    bias=entry.bias,
                    metrics={
                        "avg_return_pct": entry.avg_return_pct,
                        "relative_strength": entry.relative_strength,
                        "volume_expansion": entry.volume_expansion,
                        "regime_label": ranking.regime_label,
                    },
                )
                session.add(row)

    def allowed_sectors_from_db(self) -> set[str]:
        """
        Fetch all distinct non-null sector values from the instruments table.
        This is the ONLY authoritative source for valid sector names.
        """
        from sqlalchemy import text
        from core.data.db import get_db_session

        with get_db_session() as session:
            rows = session.execute(
                text("SELECT DISTINCT sector FROM instruments WHERE sector IS NOT NULL AND is_active = true")
            ).fetchall()
        return {row[0] for row in rows}
