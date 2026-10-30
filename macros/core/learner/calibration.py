"""
core/learner/calibration.py — Confidence calibration and Brier score evaluation.

Maps raw strategy confidence scores to empirical win probabilities, preventing
overconfident sizing during shifting volatility or regime changes.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


@dataclass
class CalibrationMetrics:
    brier_score: float
    expected_calibration_error: float
    total_samples: int
    empirical_win_rate: float
    mean_confidence: float


class ConfidenceCalibrator:
    """
    Evaluates and calibrates raw prediction confidence against realized outcomes.
    """

    def __init__(self, n_bins: int = 5) -> None:
        self.n_bins = max(3, n_bins)
        # Platt scaling parameters: logit(p) = A * conf + B
        self.a_param: float = 1.0
        self.b_param: float = 0.0
        self.is_fitted: bool = False

    def brier_score(self, confidences: list[float], outcomes: list[int | bool]) -> float:
        """
        Compute mean squared error between confidence and binary outcome (1=win, 0=loss).
        Lower is better; 0 is perfect calibration.
        """
        if not confidences or len(confidences) != len(outcomes):
            return 0.0
        sq_errs = [(float(c) - (1.0 if y else 0.0)) ** 2 for c, y in zip(confidences, outcomes, strict=False)]
        return round(sum(sq_errs) / len(sq_errs), 4)

    def evaluate(self, confidences: list[float], outcomes: list[int | bool]) -> CalibrationMetrics:
        """
        Calculate Brier score and Expected Calibration Error (ECE) across bins.
        """
        n = len(confidences)
        if n == 0:
            return CalibrationMetrics(0.0, 0.0, 0, 0.0, 0.0)

        targets = [1.0 if y else 0.0 for y in outcomes]
        brier = self.brier_score(confidences, outcomes)
        win_rate = round(sum(targets) / n, 4)
        mean_conf = round(sum(confidences) / n, 4)

        # Compute ECE over bins
        bin_boundaries = np.linspace(0.0, 1.0, self.n_bins + 1)
        ece = 0.0

        for i in range(self.n_bins):
            bin_lower = bin_boundaries[i]
            bin_upper = bin_boundaries[i + 1]

            if i == self.n_bins - 1:
                in_bin = [(c, y) for c, y in zip(confidences, targets, strict=False) if bin_lower <= c <= bin_upper]
            else:
                in_bin = [(c, y) for c, y in zip(confidences, targets, strict=False) if bin_lower <= c < bin_upper]
            bin_size = len(in_bin)
            if bin_size > 0:
                bin_conf = sum(c for c, _ in in_bin) / bin_size
                bin_acc = sum(y for _, y in in_bin) / bin_size
                ece += (bin_size / n) * abs(bin_conf - bin_acc)

        return CalibrationMetrics(
            brier_score=brier,
            expected_calibration_error=round(ece, 4),
            total_samples=n,
            empirical_win_rate=win_rate,
            mean_confidence=mean_conf,
        )

    def fit(self, confidences: list[float], outcomes: list[int | bool]) -> None:
        """
        Fit Platt scaling (logistic regression) on historical confidence vs win/loss.
        """
        if len(confidences) < 10:
            return  # Need sufficient samples for stable fitting

        x = np.array(confidences, dtype=float)
        y = np.array([1.0 if o else 0.0 for o in outcomes], dtype=float)

        # Simple gradient descent for logistic regression: logit(p) = A * x + B
        a = 1.0
        b = 0.0
        lr = 0.05
        for _ in range(100):
            logits = a * x + b
            # Safe sigmoid
            preds = 1.0 / (1.0 + np.exp(-np.clip(logits, -10.0, 10.0)))
            err = preds - y
            grad_a = np.mean(err * x)
            grad_b = np.mean(err)
            a -= lr * grad_a
            b -= lr * grad_b

        self.a_param = float(a)
        self.b_param = float(b)
        self.is_fitted = True

    def calibrate(self, raw_confidence: float) -> float:
        """
        Return calibrated probability given raw strategy confidence.
        Bounded between [0.05, 0.95].
        """
        c = max(0.0, min(1.0, float(raw_confidence)))
        if not self.is_fitted:
            return round(c, 4)

        logit = self.a_param * c + self.b_param
        prob = 1.0 / (1.0 + math.exp(-max(-10.0, min(10.0, logit))))
        # Clamp strictly
        return round(max(0.05, min(0.95, prob)), 4)
