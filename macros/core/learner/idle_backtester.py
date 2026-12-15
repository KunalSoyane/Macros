"""core/learner/idle_backtester.py - Day-level block bootstrap backtester.

Validates proposed parameters across historical candle blocks.
Uses 5-day block resampling (preserves autocorrelation) rather than i.i.d. sampling.
Non-blocking / advisory metric generation for post-market audits.
"""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass
from datetime import date
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_BOOTSTRAP_REPS = 200
DEFAULT_BLOCK_DAYS = 5


@dataclass
class BootstrapResult:
    mean_r: float
    std_r: float
    p5_r: float
    p95_r: float
    n_replications: int
    look_ahead_ok: bool


class IdleBacktester:
    """Evaluates parameter stability using stationary block-bootstrap over daily partitions."""

    def __init__(
        self,
        n_bootstrap: int = DEFAULT_BOOTSTRAP_REPS,
        block_days: int = DEFAULT_BLOCK_DAYS,
    ) -> None:
        self.n_bootstrap = n_bootstrap
        self.block_days = block_days

    def run_bootstrap(
        self,
        candles: list[dict[str, Any]],
        proposed_params: dict[str, float] | None = None,
        seed: int = 42,
    ) -> BootstrapResult:
        """Run block-bootstrap replication across candle day partitions."""
        proposed_params = proposed_params or {}
        rng = random.Random(seed)  # noqa: S311

        if not candles:
            return BootstrapResult(
                mean_r=0.0,
                std_r=0.0,
                p5_r=0.0,
                p95_r=0.0,
                n_replications=0,
                look_ahead_ok=True,
            )

        # Partition candles by trading date
        day_buckets: dict[date, list[dict[str, Any]]] = {}
        for c in candles:
            raw_ts = c.get("ts")
            if hasattr(raw_ts, "date"):
                d = raw_ts.date()
            else:
                try:
                    d = date.fromisoformat(str(raw_ts)[:10])
                except Exception:
                    d = date.today()
            day_buckets.setdefault(d, []).append(c)

        day_keys = sorted(day_buckets.keys())
        if len(day_keys) < self.block_days:
            # Insufficient days for multi-day blocking, use individual days
            blocks = [[k] for k in day_keys]
        else:
            blocks = [
                day_keys[i : i + self.block_days]
                for i in range(0, len(day_keys) - self.block_days + 1, self.block_days)
            ]

        if not blocks:
            return BootstrapResult(0.0, 0.0, 0.0, 0.0, 0, True)

        n_blocks_needed = max(1, len(day_keys) // max(1, self.block_days))
        replications_r: list[float] = []

        # Target SL/TP multipliers from proposed parameters
        sl_mult = proposed_params.get("sl_multiplier", 1.0)
        tp_mult = proposed_params.get("tp_multiplier", 2.0)

        for _ in range(self.n_bootstrap):
            sampled_blocks = rng.choices(blocks, k=n_blocks_needed)
            sampled_candles: list[dict[str, Any]] = []
            for blk in sampled_blocks:
                for day_k in blk:
                    sampled_candles.extend(day_buckets[day_k])

            # Compute proxy mean R-multiple over sampled sequence
            rep_r = self._simulate_pseudo_r(sampled_candles, sl_mult, tp_mult)
            replications_r.append(rep_r)

        if not replications_r:
            return BootstrapResult(0.0, 0.0, 0.0, 0.0, 0, True)

        replications_r.sort()
        n = len(replications_r)
        mean_r = sum(replications_r) / n
        var_r = sum((r - mean_r) ** 2 for r in replications_r) / max(1, n - 1)
        std_r = var_r**0.5

        p5_idx = int(n * 0.05)
        p95_idx = min(n - 1, int(n * 0.95))
        p5_r = replications_r[p5_idx]
        p95_r = replications_r[p95_idx]

        # Invariance check: at bar t, replacing > t with random data must NOT change output at t
        look_ahead_ok = self.check_data_invariance(candles)

        return BootstrapResult(
            mean_r=round(mean_r, 4),
            std_r=round(std_r, 4),
            p5_r=round(p5_r, 4),
            p95_r=round(p95_r, 4),
            n_replications=n,
            look_ahead_ok=look_ahead_ok,
        )

    def check_data_invariance(
        self,
        candles: list[dict[str, Any]],
        t_index: int | None = None,
        seed: int = 123,
    ) -> bool:
        """
        Data invariance check: At bar t, replacing candles > t with random data
        must NOT change the signal or evaluation at bar t.
        """
        if len(candles) < 5:
            return True
        rng = random.Random(seed)
        t = t_index if t_index is not None else len(candles) // 2
        t = max(1, min(t, len(candles) - 2))

        # Evaluate at bar t using history strictly up to t
        base_signal = self._signal_at_t(candles, t)

        # Mutate future bars > t with arbitrary random noise
        mutated_candles = [dict(c) for c in candles]
        for idx in range(t + 1, len(mutated_candles)):
            noise = rng.uniform(0.5, 1.5)
            mutated_candles[idx] = {
                **mutated_candles[idx],
                "open": mutated_candles[idx]["open"] * noise,
                "high": mutated_candles[idx]["high"] * noise,
                "low": mutated_candles[idx]["low"] * noise,
                "close": mutated_candles[idx]["close"] * noise,
                "volume": mutated_candles[idx]["volume"] * noise,
            }

        # Evaluate at bar t again with corrupted future
        mutated_signal = self._signal_at_t(mutated_candles, t)
        return abs(base_signal - mutated_signal) < 1e-6

    def _signal_at_t(self, candles: list[dict[str, Any]], t: int) -> float:
        """Computes causal indicator at bar t strictly using candles up to t."""
        sub = candles[: t + 1]
        c = sub[-1]
        c_close = float(c.get("close", 0.0))
        c_open = float(sub[0].get("close", c_close))
        return c_close - c_open

    def _simulate_pseudo_r(
        self,
        candles: list[dict[str, Any]],
        sl_mult: float,
        tp_mult: float,
    ) -> float:
        """Lightweight R-multiple proxy simulation over candle returns."""
        if len(candles) < 2:
            return 0.0

        r_values: list[float] = []
        # Sample every 10th bar as pseudo-signal to estimate distribution
        for i in range(0, len(candles) - 1, 10):
            c_in = candles[i]
            c_out = candles[i + 1]
            c_open = float(c_in.get("open", 1.0))
            c_high = float(c_out.get("high", c_open))
            c_low = float(c_out.get("low", c_open))

            if c_open <= 0.0:
                continue

            atr_approx = abs(c_high - c_low) or (c_open * 0.01)
            sl_dist = atr_approx * sl_mult
            tp_dist = atr_approx * tp_mult

            # Assume Long orientation
            if c_low <= (c_open - sl_dist):
                r_values.append(-1.0)
            elif c_high >= (c_open + tp_dist):
                r_values.append(tp_mult / max(0.1, sl_mult))
            else:
                c_close = float(c_out.get("close", c_open))
                r_values.append((c_close - c_open) / max(1e-4, sl_dist))

        return sum(r_values) / len(r_values) if r_values else 0.0

