"""
core/learner/bandit.py — Strategy weight Multi-Armed Bandit (Bayesian Thompson Sampling).

Adapts strategy weights dynamically based on realized win rates while enforcing:
  - Exploration floor (minimum weight 0.10) to prevent starvation.
  - Maximum weight cap (0.80) to maintain portfolio diversification.
  - Beta-Bernoulli conjugate updating with decay for non-stationary market regimes.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

BanditKey = tuple[str, str, str]  # (strategy_name, regime_label, vol_bucket)

VOL_LOW_THRESH = 0.010   # ATR/price < 1% -> LOW
VOL_HIGH_THRESH = 0.025  # ATR/price > 2.5% -> HIGH


def get_vol_bucket(atr_pct: float) -> str:
    """Classify volatility percentage into LOW, MED, or HIGH bucket."""
    if atr_pct < VOL_LOW_THRESH:
        return "LOW"
    if atr_pct > VOL_HIGH_THRESH:
        return "HIGH"
    return "MED"


@dataclass
class BanditArm:
    strategy_name: str
    alpha: float = 1.0  # Pseudo-wins (prior)
    beta: float = 1.0   # Pseudo-losses (prior)
    total_trades: int = 0
    total_wins: int = 0
    total_pnl: float = 0.0

    @property
    def win_rate(self) -> float:
        return (self.total_wins / self.total_trades) if self.total_trades > 0 else 0.5


DEFAULT_STRATEGY_NAMES: list[str] = [
    "orb",
    "vwap_pullback",
    "gap_and_go",
    "sector_rs",
    "squeeze_breakout",
    "mean_reversion",
    "donchian_breakout",
]


class StrategyBandit:
    """
    Bayesian Thompson Sampling bandit for adaptive strategy allocation
    with Empirical-Bayes hyper-prior pooling and PostgreSQL persistence.
    """

    def __init__(
        self,
        strategy_names: list[str] | None = None,
        min_weight: float = 0.10,
        max_weight: float = 0.80,
        decay_factor: float = 0.98,  # Exponential decay for recency
        seed: int | None = None,
    ) -> None:
        if strategy_names is not None:
            self.strategy_names = list(strategy_names)
        else:
            self.strategy_names = list(DEFAULT_STRATEGY_NAMES)
        self.min_weight = min_weight
        self.max_weight = max_weight
        self.decay_factor = decay_factor
        self.rng = np.random.default_rng(seed)

        self.arms: dict[str, BanditArm] = {
            name: BanditArm(strategy_name=name) for name in self.strategy_names
        }
        self.pooled_arms: dict[BanditKey, BanditArm] = {}

    def _compute_hyper_prior(self) -> tuple[float, float]:
        """
        Empirical-Bayes: compute population prior (alpha0, beta0) as the
        mean of all observed pooled arm alphas and betas.
        """
        if not self.pooled_arms:
            return 1.0, 1.0
        all_arms = list(self.pooled_arms.values())
        alpha0 = sum(a.alpha for a in all_arms) / len(all_arms)
        beta0 = sum(a.beta for a in all_arms) / len(all_arms)
        return max(1.0, alpha0), max(1.0, beta0)

    def update_pooled(
        self,
        strategy: str,
        regime_label: str,
        vol_bucket_str: str,
        won: bool,
        weight: float = 1.0,
        pnl: float = 0.0,
    ) -> None:
        """
        Update arm prior conditioned on (strategy, regime, volatility) triplet.
        Seeds new arms from Empirical-Bayes hyper-prior.
        """
        key: BanditKey = (strategy, regime_label, vol_bucket_str)
        if key not in self.pooled_arms:
            alpha0, beta0 = self._compute_hyper_prior()
            self.pooled_arms[key] = BanditArm(
                strategy_name=f"{strategy}|{regime_label}|{vol_bucket_str}",
                alpha=alpha0,
                beta=beta0,
            )

        arm = self.pooled_arms[key]
        arm.alpha = max(1.0, arm.alpha * self.decay_factor)
        arm.beta = max(1.0, arm.beta * self.decay_factor)

        if won:
            arm.alpha += weight
            arm.total_wins += 1
        else:
            arm.beta += weight

        arm.total_trades += 1
        arm.total_pnl += pnl

    def persist_state(self, session: Any) -> None:
        """Serialize bandit state to learner_parameters extra_data field."""
        from sqlalchemy import select

        from core.data.models import LearnerParameter

        state = {
            "arms": {
                k: {
                    "alpha": a.alpha,
                    "beta": a.beta,
                    "total_trades": a.total_trades,
                    "total_wins": a.total_wins,
                    "total_pnl": a.total_pnl,
                }
                for k, a in self.arms.items()
            },
            "pooled_arms": {
                "|".join(k): {
                    "alpha": a.alpha,
                    "beta": a.beta,
                    "total_trades": a.total_trades,
                    "total_wins": a.total_wins,
                    "total_pnl": a.total_pnl,
                }
                for k, a in self.pooled_arms.items()
            },
        }

        row = session.execute(
            select(LearnerParameter).where(
                LearnerParameter.param_name == "__bandit_state__",
                LearnerParameter.param_scope == "global",
            )
        ).scalar_one_or_none()

        if row:
            row.extra_data = json.dumps(state)
        else:
            row = LearnerParameter(
                param_name="__bandit_state__",
                param_scope="global",
                current_value=0.0,
                min_bound=0.0,
                max_bound=0.0,
                version=1,
                extra_data=json.dumps(state),
            )
            session.add(row)
        session.commit()

    @classmethod
    def load_state(cls, session: Any, seed: int | None = None) -> StrategyBandit:
        """Hydrate bandit from learner_parameters extra_data field."""
        from sqlalchemy import select

        from core.data.models import LearnerParameter

        bandit = cls(seed=seed)
        try:
            row = session.execute(
                select(LearnerParameter).where(
                    LearnerParameter.param_name == "__bandit_state__",
                    LearnerParameter.param_scope == "global",
                )
            ).scalar_one_or_none()

            if row and row.extra_data:
                state = json.loads(row.extra_data)
                for name, d in state.get("arms", {}).items():
                    if name in bandit.arms:
                        bandit.arms[name].alpha = float(d.get("alpha", 1.0))
                        bandit.arms[name].beta = float(d.get("beta", 1.0))
                        bandit.arms[name].total_trades = int(d.get("total_trades", 0))
                        bandit.arms[name].total_wins = int(d.get("total_wins", 0))
                        bandit.arms[name].total_pnl = float(d.get("total_pnl", 0.0))

                for key_str, d in state.get("pooled_arms", {}).items():
                    parts = key_str.split("|")
                    if len(parts) == 3:
                        key: BanditKey = (parts[0], parts[1], parts[2])
                        bandit.pooled_arms[key] = BanditArm(
                            strategy_name=key_str,
                            alpha=float(d.get("alpha", 1.0)),
                            beta=float(d.get("beta", 1.0)),
                            total_trades=int(d.get("total_trades", 0)),
                            total_wins=int(d.get("total_wins", 0)),
                            total_pnl=float(d.get("total_pnl", 0.0)),
                        )
        except Exception as exc:
            logger.warning("StrategyBandit: failed hydrating state from DB: %s", exc)

        return bandit

    def initial_weights(self) -> dict[str, float]:
        """Return equal starting weights across all configured arms."""
        n_arms = len(self.arms)
        if n_arms == 0:
            return {}
        w = round(1.0 / n_arms, 4)
        weights = {name: w for name in self.arms}
        diff = round(1.0 - sum(weights.values()), 4)
        if diff != 0.0 and weights:
            last_key = list(weights.keys())[-1]
            weights[last_key] = round(weights[last_key] + diff, 4)
        return weights

    def update(self, strategy_name: str, won: bool, pnl: float = 0.0) -> None:
        """Update arm prior with new trade outcome."""
        if strategy_name not in self.arms:
            self.arms[strategy_name] = BanditArm(strategy_name=strategy_name)

        arm = self.arms[strategy_name]
        # Decay previous observations slightly to favor recent regime
        arm.alpha = max(1.0, arm.alpha * self.decay_factor)
        arm.beta = max(1.0, arm.beta * self.decay_factor)

        if won:
            arm.alpha += 1.0
            arm.total_wins += 1
        else:
            arm.beta += 1.0

        arm.total_trades += 1
        arm.total_pnl += pnl

    def sample_weights(self) -> dict[str, float]:
        """
        Draw Thompson samples and return normalized, bounded weights.
        """
        samples: dict[str, float] = {}
        for name, arm in self.arms.items():
            # Sample theta ~ Beta(alpha, beta)
            sample = float(self.rng.beta(arm.alpha, arm.beta))
            samples[name] = max(0.01, sample)

        total_sample = sum(samples.values())
        norm_samples = {name: s / total_sample for name, s in samples.items()}

        # Allocate exploration floor first, then distribute remaining budget proportionally
        n_arms = len(self.arms)
        effective_floor = min(self.min_weight, 1.0 / n_arms) if n_arms > 0 else 0.0
        floor_budget = n_arms * effective_floor
        remaining_budget = max(0.0, 1.0 - floor_budget)

        allocated: dict[str, float] = {}
        for name, p in norm_samples.items():
            w = effective_floor + (remaining_budget * p)
            allocated[name] = min(self.max_weight, w)

        tot = sum(allocated.values())
        final_weights = {name: round(w / tot, 4) for name, w in allocated.items()}
        return final_weights

    def get_stats(self) -> dict[str, Any]:
        """Return overview of all arms."""
        return {
            name: {
                "alpha": round(arm.alpha, 2),
                "beta": round(arm.beta, 2),
                "total_trades": arm.total_trades,
                "win_rate": round(arm.win_rate, 4),
                "total_pnl": round(arm.total_pnl, 2),
            }
            for name, arm in self.arms.items()
        }
