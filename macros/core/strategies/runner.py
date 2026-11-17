"""
core/strategies/runner.py — Strategy runner and proposal pipeline.

Responsibilities:
  1. Load all enabled strategy instances (from built-ins + DB params).
  2. For each symbol in the screener shortlist, call every strategy.
  3. Collect results, tag with cycle_id, cap at PROPOSALS_PER_CYCLE (5).
  4. Persist all proposals to the proposals table.
  5. Return proposals to the allocator.

Strategies are instantiated fresh each cycle from DB params to pick up
any learner-applied parameter changes without a restart.

Built-in strategies are imported WITHOUT the sandbox guard because they are
part of the core codebase (already reviewed). External plugin modules
loaded from user-defined paths DO go through StrategyImportGuard.
"""

from __future__ import annotations

import inspect
import logging
import uuid
from typing import TYPE_CHECKING

from config import settings
from core.analysis.indicators import TechnicalSnapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.base import BaseStrategy
from core.strategies.breakout import BreakoutStrategy
from core.strategies.donchian_breakout import DonchianBreakoutStrategy
from core.strategies.gap_and_go import GapAndGoStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.momentum import MomentumStrategy
from core.strategies.orb import ORBStrategy
from core.strategies.proposal import Proposal
from core.strategies.sector_rs import SectorRSStrategy
from core.strategies.squeeze_breakout import SqueezeBreakoutStrategy
from core.strategies.vwap_pullback import VWAPPullbackStrategy

if TYPE_CHECKING:
    from core.analysis.screener import ScreenedSymbol

logger = logging.getLogger(__name__)

# ── Built-in strategy classes ─────────────────────────────────────────────────

_BUILTIN_STRATEGIES: dict[str, type[BaseStrategy]] = {
    "orb": ORBStrategy,
    "vwap_pullback": VWAPPullbackStrategy,
    "gap_and_go": GapAndGoStrategy,
    "sector_rs": SectorRSStrategy,
    "squeeze_breakout": SqueezeBreakoutStrategy,
    "mean_reversion": MeanReversionStrategy,
    "donchian_breakout": DonchianBreakoutStrategy,
    "momentum": MomentumStrategy,
    "breakout": BreakoutStrategy,
}

_STRATEGY_ENABLE_FLAGS: dict[str, str] = {
    "orb": "STRATEGY_ORB_ENABLED",
    "vwap_pullback": "STRATEGY_VWAP_PULLBACK_ENABLED",
    "gap_and_go": "STRATEGY_GAP_AND_GO_ENABLED",
    "sector_rs": "STRATEGY_SECTOR_RS_ENABLED",
    "squeeze_breakout": "STRATEGY_SQUEEZE_BREAKOUT_ENABLED",
    "mean_reversion": "STRATEGY_MEAN_REVERSION_ENABLED",
    "donchian_breakout": "STRATEGY_DONCHIAN_BREAKOUT_ENABLED",
    "momentum": "STRATEGY_MOMENTUM_ENABLED",
    "breakout": "STRATEGY_BREAKOUT_ENABLED",
}


def _load_strategy_params(name: str) -> dict:
    """Fetch strategy params from DB, fall back to empty dict if missing."""
    try:
        from sqlalchemy import text

        from core.data.db import get_db_session

        with get_db_session() as session:
            row = session.execute(
                text("SELECT params FROM strategies WHERE name = :n AND enabled = true"),
                {"n": name},
            ).fetchone()
        return row[0] if row and row[0] else {}
    except Exception as exc:
        logger.warning("Could not load params for strategy %r: %s", name, exc)
        return {}


def _instantiate_strategy(name: str, cls: type[BaseStrategy], equity: float) -> BaseStrategy:
    """Create a strategy instance using live DB params."""
    params = _load_strategy_params(name)
    init_kwargs = {
        "equity": equity,
        "max_risk_pct": settings.MAX_RISK_PER_TRADE_PCT,
        "max_leverage": settings.MAX_LEVERAGE,
    }
    init_kwargs.update({k: v for k, v in params.items() if k not in init_kwargs})

    # Only pass kwargs that the __init__ actually accepts
    valid = inspect.signature(cls.__init__).parameters
    filtered = {k: v for k, v in init_kwargs.items() if k in valid}
    return cls(**filtered)


class StrategyRunner:
    """
    Orchestrates strategy generation for one cycle.

    Args:
        candle_data:  {symbol: {highs, lows, closes, volumes, volume, avg_volume, sector}}
                      Same dict as AnalysisPipeline uses.
    """

    def run(
        self,
        shortlist: list[ScreenedSymbol],
        snapshots: dict[str, TechnicalSnapshot],
        regime: RegimeSnapshot,
        candle_data: dict[str, dict],
        equity: float,
    ) -> list[Proposal]:
        """
        Generate proposals for all shortlisted symbols.

        Returns up to PROPOSALS_PER_CYCLE (5) proposals sorted by confidence.
        """
        cycle_id = uuid.uuid4().hex
        all_proposals: list[Proposal] = []

        # Instantiate all enabled strategies with live DB params
        strategies: list[BaseStrategy] = []
        for name, cls in _BUILTIN_STRATEGIES.items():
            flag = _STRATEGY_ENABLE_FLAGS.get(name)
            if flag and not getattr(settings, flag, True):
                continue
            strategies.append(_instantiate_strategy(name, cls, equity))

        for screened in shortlist:
            sym = screened.symbol
            snap = snapshots.get(sym)
            if snap is None:
                logger.debug("Runner: no snapshot for %r, skipping", sym)
                continue

            raw = candle_data.get(sym, {})
            volume = raw.get("volume", 0.0)
            avg_volume = raw.get("avg_volume", 0.0)
            sector = raw.get("sector", screened.sector)

            for strat in strategies:
                try:
                    # Inject volume context for breakout strategy
                    if hasattr(strat, "set_volume_context"):
                        strat.set_volume_context(volume, avg_volume)

                    proposal = strat.generate(sym, snap, regime)
                    if proposal is not None:
                        proposal.cycle_id = cycle_id
                        proposal.sector = sector
                        all_proposals.append(proposal)
                except Exception as exc:
                    logger.error(
                        "Strategy %r raised for %r: %s", strat.name, sym, exc
                    )

        active_version = self._get_active_params_version()

        # Sort by confidence, split into selected and shadow
        all_proposals.sort(key=lambda p: p.confidence, reverse=True)
        selected = all_proposals[: settings.PROPOSALS_PER_CYCLE]
        shadow = all_proposals[settings.PROPOSALS_PER_CYCLE :]

        logger.info(
            "Runner: cycle=%s generated=%d selected=%d shadow=%d",
            cycle_id,
            len(all_proposals),
            len(selected),
            len(shadow),
        )

        # Full funnel logging: persist ALL to predictions table
        if selected or shadow:
            self._persist_predictions(selected, is_shadow=False, params_version=active_version)
            self._persist_predictions(shadow, is_shadow=True, params_version=active_version)

        # Persist selected to proposals table
        if selected:
            self._persist(selected)

        return selected

    def _get_active_params_version(self) -> int | None:
        """Fetch latest active version number from params_versions table."""
        try:
            from core.data.db import get_db_session
            from core.data.models import ParamsVersion
            from sqlalchemy import select

            with get_db_session() as session:
                row = session.execute(
                    select(ParamsVersion).order_by(ParamsVersion.version.desc())
                ).scalars().first()
                return row.version if row else None
        except Exception as exc:
            logger.debug("Runner: could not fetch active params version: %s", exc)
            return None

    def _persist_predictions(
        self,
        proposals: list[Proposal],
        is_shadow: bool,
        params_version: int | None,
    ) -> None:
        """Persist full funnel proposals to predictions table with cost metrics."""
        try:
            from core.data.db import get_db_session
            from exec.fees import calculate_round_trip_fees
            from sqlalchemy import text

            with get_db_session() as session:
                for p in proposals:
                    cost_r: float | None = None
                    breakeven_p: float | None = None
                    try:
                        risk = abs(p.entry_price - p.sl) * max(1, p.requested_qty)
                        if risk > 0.0:
                            fb = calculate_round_trip_fees(
                                product="equity_intraday",
                                qty=max(1, p.requested_qty),
                                entry_price=p.entry_price,
                                exit_price=p.tp,
                            )
                            rr = abs(p.tp - p.entry_price) / abs(p.entry_price - p.sl)
                            cost_r = round(fb.total_fee / risk, 4)
                            if (rr - cost_r + 1.0) > 0.0:
                                breakeven_p = round(cost_r / (rr - cost_r + 1.0), 4)
                    except Exception:
                        pass

                    session.execute(
                        text("""
                            INSERT INTO predictions
                                (cycle_id, symbol, strategy_name, predicted_confidence,
                                 predicted_direction, is_shadow, cost_r, breakeven_p,
                                 params_version, is_fault, created_at)
                            VALUES
                                (:cid, :sym, :strat, :conf, :pdir,
                                 :shadow, :cost_r, :bp, :pv, false, now())
                        """),
                        {
                            "cid": p.cycle_id,
                            "sym": p.symbol,
                            "strat": p.strategy,
                            "conf": p.confidence,
                            "pdir": p.side,
                            "shadow": is_shadow,
                            "cost_r": cost_r,
                            "bp": breakeven_p,
                            "pv": params_version,
                        },
                    )
                session.commit()
        except Exception as exc:
            logger.error("Runner: failed to persist predictions: %s", exc)

    def _persist(self, proposals: list[Proposal]) -> None:
        """Write proposals to Postgres."""
        try:
            from sqlalchemy import text

            from core.data.db import get_db_session

            with get_db_session() as session:
                for p in proposals:
                    session.execute(text("""
                        INSERT INTO proposals
                            (proposal_id, cycle_id, strategy, symbol, side,
                             entry_price, sl, tp, requested_qty, risk_pct,
                             confidence, reasoning, regime_label, sector, ts)
                        VALUES
                            (:pid, :cid, :strat, :sym, :side,
                             :entry, :sl, :tp, :qty, :risk_pct,
                             :conf, :reasoning::jsonb, :regime, :sector, now())
                        ON CONFLICT (proposal_id) DO NOTHING
                    """), {
                        "pid": p.proposal_id,
                        "cid": p.cycle_id,
                        "strat": p.strategy,
                        "sym": p.symbol,
                        "side": p.side,
                        "entry": p.entry_price,
                        "sl": p.sl,
                        "tp": p.tp,
                        "qty": p.requested_qty,
                        "risk_pct": p.risk_pct,
                        "conf": p.confidence,
                        "reasoning": __import__("json").dumps(p.reasoning),
                        "regime": p.regime_label,
                        "sector": p.sector,
                    })
        except Exception as exc:
            logger.error("Runner: failed to persist proposals: %s", exc)
