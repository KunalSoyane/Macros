"""
core/learner/bandit.py — Strategy weight Gaussian Multi-Armed Bandit (Thompson Sampling).

Phase 3.6 specification:
- Replaces Beta-Bernoulli with a Gaussian Thompson sampler on continuous realized_r_net per arm.
- Contexted by (strategy, regime_label, vol_bucket) with pooled strategy fallback when an arm
  has fewer than 5 observations.
- Enforces an immutable exploration FLOOR from BANDIT_MIN_WEIGHT (0.05) in code, independent
  of PARAM_BOUNDS, which holds even after 100 consecutive losses.
- Weights affect relative sizing and ranking only inside hard caps; never raises sizing above MAX_RISK_PER_TRADE_PCT.
- Serializes and hydrates complete posterior state to learner_parameters extra_data field.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from config import BANDIT_MIN_WEIGHT, settings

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
    n_obs: float = 0.0         # Discounted effective observation count
    sum_r: float = 0.0         # Discounted running sum of realized_r_net
    sum_r_sq: float = 0.0      # Discounted running sum of squared realized_r_net
    prior_mean: float = 0.0    # Prior mean R
    prior_var: float = 1.0     # Prior variance
    total_trades: int = 0
    total_wins: int = 0
    total_pnl: float = 0.0

    @property
    def mean_r(self) -> float:
        return (self.sum_r / self.n_obs) if self.n_obs > 0 else self.prior_mean

    @property
    def var_r(self) -> float:
        if self.n_obs < 2:
            return self.prior_var
        sample_var = (self.sum_r_sq - (self.sum_r ** 2 / self.n_obs)) / max(1.0, self.n_obs - 1)
        return max(0.10, sample_var)

    def posterior(self) -> tuple[float, float]:
        """Compute Normal-Normal conjugate posterior mean and variance."""
        tau_0 = 1.0 / max(1e-4, self.prior_var)
        s_var = self.var_r
        tau_d = self.n_obs / max(1e-4, s_var)
        tau_post = tau_0 + tau_d
        post_var = 1.0 / tau_post
        post_mean = ((tau_0 * self.prior_mean) + (self.sum_r / max(1e-4, s_var))) / tau_post
        return post_mean, post_var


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
    Gaussian Thompson Sampling bandit on realized net R multiples with
    contextual pooling, minimum weight floor (0.05), and DB persistence.
    """

    def __init__(
        self,
        strategy_names: list[str] | None = None,
        min_weight: float = BANDIT_MIN_WEIGHT,
        max_weight: float = 0.80,
        decay_factor: float = 0.98,  # Exponential decay for recency
        seed: int | None = None,
    ) -> None:
        self.strategy_names = list(strategy_names) if strategy_names is not None else list(DEFAULT_STRATEGY_NAMES)
        self.min_weight = max(BANDIT_MIN_WEIGHT, min_weight)
        self.max_weight = max_weight
        self.decay_factor = decay_factor
        self.rng = np.random.default_rng(seed)

        self.arms: dict[str, BanditArm] = {
            name: BanditArm(strategy_name=name) for name in self.strategy_names
        }
        self.pooled_arms: dict[BanditKey, BanditArm] = {}

    def update(
        self,
        strategy_name: str,
        won: bool | None = None,
        pnl: float = 0.0,
        realized_r_net: float | None = None,
        weight: float = 1.0,
    ) -> None:
        """Update strategy global arm with realized_r_net outcome."""
        if strategy_name not in self.arms:
            self.arms[strategy_name] = BanditArm(strategy_name=strategy_name)

        r_val = realized_r_net if realized_r_net is not None else pnl
        arm = self.arms[strategy_name]

        # Apply recency decay
        arm.n_obs = arm.n_obs * self.decay_factor + weight
        arm.sum_r = arm.sum_r * self.decay_factor + (weight * r_val)
        arm.sum_r_sq = arm.sum_r_sq * self.decay_factor + (weight * (r_val ** 2))

        arm.total_trades += 1
        if r_val > 0 or (won is True):
            arm.total_wins += 1
        arm.total_pnl += pnl

    def update_pooled(
        self,
        strategy: str,
        regime_label: str,
        vol_bucket_str: str,
        won: bool | None = None,
        weight: float = 1.0,
        pnl: float = 0.0,
        realized_r_net: float | None = None,
    ) -> None:
        """Update contextual arm prior conditioned on (strategy, regime, vol) triplet."""
        key: BanditKey = (strategy, regime_label, vol_bucket_str)
        if key not in self.pooled_arms:
            base_arm = self.arms.get(strategy)
            p_mean = base_arm.mean_r if base_arm else 0.0
            p_var = base_arm.var_r if base_arm else 1.0
            self.pooled_arms[key] = BanditArm(
                strategy_name=f"{strategy}|{regime_label}|{vol_bucket_str}",
                prior_mean=p_mean,
                prior_var=p_var,
            )

        r_val = realized_r_net if realized_r_net is not None else pnl
        arm = self.pooled_arms[key]

        arm.n_obs = arm.n_obs * self.decay_factor + weight
        arm.sum_r = arm.sum_r * self.decay_factor + (weight * r_val)
        arm.sum_r_sq = arm.sum_r_sq * self.decay_factor + (weight * (r_val ** 2))

        arm.total_trades += 1
        if r_val > 0 or (won is True):
            arm.total_wins += 1
        arm.total_pnl += pnl

        # Also update global arm
        self.update(strategy, won=won, pnl=pnl, realized_r_net=r_val, weight=weight)

    def sample_weights(
        self,
        regime_label: str = "UNKNOWN",
        vol_bucket_str: str = "MED",
    ) -> dict[str, float]:
        """
        Draw Gaussian Thompson samples across arms and enforce the minimum weight floor.
        If an arm has < 5 observations in the specific context, blends with pooled global arm.
        """
        raw_samples: dict[str, float] = {}

        for name in self.strategy_names:
            key: BanditKey = (name, regime_label, vol_bucket_str)
            target_arm = self.arms[name]
            if key in self.pooled_arms and self.pooled_arms[key].n_obs >= 5:
                target_arm = self.pooled_arms[key]

            post_mean, post_var = target_arm.posterior()
            # Draw sample from Gaussian posterior
            sample_r = float(self.rng.normal(post_mean, math.sqrt(max(1e-4, post_var))))
            # Softplus transform to map real-valued R to positive weight score
            raw_samples[name] = math.log1p(math.exp(sample_r))

        tot_raw = sum(raw_samples.values()) or 1.0
        norm_samples = {name: s / tot_raw for name, s in raw_samples.items()}

        # Allocate minimum exploration floor first, then distribute remaining budget proportionally
        n_arms = len(self.strategy_names)
        effective_floor = self.min_weight
        floor_budget = n_arms * effective_floor
        remaining_budget = max(0.0, 1.0 - floor_budget)

        allocated: dict[str, float] = {}
        for name, p in norm_samples.items():
            w = effective_floor + (remaining_budget * p)
            allocated[name] = min(self.max_weight, w)

        tot = sum(allocated.values())
        final_weights = {name: round(w / tot, 4) for name, w in allocated.items()}
        return final_weights

    def initial_weights(self) -> dict[str, float]:
        """Return equal starting weights across all configured arms."""
        n_arms = len(self.strategy_names)
        if n_arms == 0:
            return {}
        w = round(1.0 / n_arms, 4)
        weights = {name: w for name in self.strategy_names}
        diff = round(1.0 - sum(weights.values()), 4)
        if diff != 0.0 and weights:
            last_key = list(weights.keys())[-1]
            weights[last_key] = round(weights[last_key] + diff, 4)
        return weights

    def get_weights(self) -> dict[str, float]:
        """Return current normalized weights sampled from Thompson Sampler."""
        return self.sample_weights()

    def persist_state(self, session: Any) -> None:
        """Serialize Gaussian bandit state to learner_parameters extra_data field."""
        from sqlalchemy import select
        from core.data.models import LearnerParameter

        state = {
            "arms": {
                k: {
                    "n_obs": a.n_obs,
                    "sum_r": a.sum_r,
                    "sum_r_sq": a.sum_r_sq,
                    "prior_mean": a.prior_mean,
                    "prior_var": a.prior_var,
                    "total_trades": a.total_trades,
                    "total_wins": a.total_wins,
                    "total_pnl": a.total_pnl,
                }
                for k, a in self.arms.items()
            },
            "pooled_arms": {
                "|".join(k): {
                    "n_obs": a.n_obs,
                    "sum_r": a.sum_r,
                    "sum_r_sq": a.sum_r_sq,
                    "prior_mean": a.prior_mean,
                    "prior_var": a.prior_var,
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
        """Hydrate Gaussian bandit from learner_parameters extra_data field."""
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
                        arm = bandit.arms[name]
                        arm.n_obs = float(d.get("n_obs", 0.0))
                        arm.sum_r = float(d.get("sum_r", 0.0))
                        arm.sum_r_sq = float(d.get("sum_r_sq", 0.0))
                        arm.prior_mean = float(d.get("prior_mean", 0.0))
                        arm.prior_var = float(d.get("prior_var", 1.0))
                        arm.total_trades = int(d.get("total_trades", 0))
                        arm.total_wins = int(d.get("total_wins", 0))
                        arm.total_pnl = float(d.get("total_pnl", 0.0))

                for key_str, d in state.get("pooled_arms", {}).items():
                    parts = key_str.split("|")
                    if len(parts) == 3:
                        key: BanditKey = (parts[0], parts[1], parts[2])
                        bandit.pooled_arms[key] = BanditArm(
                            strategy_name=key_str,
                            n_obs=float(d.get("n_obs", 0.0)),
                            sum_r=float(d.get("sum_r", 0.0)),
                            sum_r_sq=float(d.get("sum_r_sq", 0.0)),
                            prior_mean=float(d.get("prior_mean", 0.0)),
                            prior_var=float(d.get("prior_var", 1.0)),
                            total_trades=int(d.get("total_trades", 0)),
                            total_wins=int(d.get("total_wins", 0)),
                            total_pnl=float(d.get("total_pnl", 0.0)),
                        )
        except Exception as exc:
            logger.warning("StrategyBandit: failed hydrating state from DB: %s", exc)

        return bandit

    def get_stats(self) -> dict[str, Any]:
        """Return overview of all arms."""
        return {
            name: {
                "mean_r": round(arm.mean_r, 4),
                "var_r": round(arm.var_r, 4),
                "n_obs": round(arm.n_obs, 2),
                "total_trades": arm.total_trades,
                "total_pnl": round(arm.total_pnl, 2),
            }
            for name, arm in self.arms.items()
        }
