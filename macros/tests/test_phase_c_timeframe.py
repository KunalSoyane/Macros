"""
tests/test_phase_c_timeframe.py — Phase C: Signal Timeframe & Pre-Screen Verification.

Verifies:
C1. Read-only configuration constants are properly registered.
C2. 15m resampling respects session boundaries and excludes in-progress bars.
C3. Fee-viability pre-screen blocks trades where required SL > FEE_VIABILITY_K * ATR%.
C5. Optimizer bounds lockdown:
    - confidence_threshold: [0.45, 0.85]
    - sl_multiplier: [0.8, 2.5]
    - tp_multiplier: [1.6, 5.0]
    - Invariant: tp_multiplier >= 2.0 * sl_multiplier (RR >= 2.0)
    - Grid pairs have rr >= 2.0.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from config import settings
from core.analysis.screener import check_fee_viability
from core.data.resampler import resample_1m_to_timeframe
from core.data.validator import CandleData
from core.learner.constraints import ConstraintChecker
from core.learner.optimizer import BoundedOptimizer, GridOptimizer

IST = timezone(timedelta(hours=5, minutes=30))


class TestPhaseC1ConfigConstants:
    """C1: Verify new read-only config constants."""

    def test_timeframe_constants_exist(self) -> None:
        assert hasattr(settings, "TIMEFRAME_MODE")
        assert hasattr(settings, "TIMEFRAME_DEFAULT")
        assert hasattr(settings, "ALLOWED_TIMEFRAMES")
        assert "5m" in settings.ALLOWED_TIMEFRAMES
        assert "15m" in settings.ALLOWED_TIMEFRAMES

    def test_risk_and_sanity_constants_exist(self) -> None:
        assert getattr(settings, "SANITY_MAX_DEVIATION_PCT") == 3.0
        assert getattr(settings, "REACH_QUANTILE") == 0.80
        assert getattr(settings, "FEE_VIABILITY_K") == 1.0
        assert getattr(settings, "ACTIVE_QUOTE_MAX_AGE_SEC") == 60


class TestPhaseC2TimeframeResampling:
    """C2: 15m resampling and timeframe awareness."""

    def test_15m_resampling_session_alignment(self) -> None:
        """15m bars must align to 09:15 session origin."""
        base_dt = datetime(2026, 10, 30, 9, 15, 0, tzinfo=IST)
        now_dt = datetime(2026, 10, 30, 9, 46, 0, tzinfo=IST)  # Minute 46 (09:45 closed)

        candles_1m = [
            CandleData(
                symbol="HAL",
                ts=(base_dt + timedelta(minutes=m)).astimezone(timezone.utc),
                open=4500.0 + m,
                high=4505.0 + m,
                low=4495.0 + m,
                close=4502.0 + m,
                volume=100.0,
                interval="1m",
                source="upstox_live",
            )
            for m in range(31)  # 09:15 through 09:45
        ]

        res_15m = resample_1m_to_timeframe(candles_1m, timeframe="15m", exclude_in_progress=True, now=now_dt)
        # Should have 2 completed 15m bars: 09:15-09:30 and 09:30-09:45
        assert len(res_15m) == 2
        assert res_15m[0].ts.astimezone(IST).minute == 15
        assert res_15m[1].ts.astimezone(IST).minute == 30
        assert res_15m[0].interval == "15m"


class TestPhaseC3FeeViabilityPreScreen:
    """C3: Fee-viability pre-screen gate."""

    def test_unviable_low_atr_stock_rejected(self) -> None:
        """Stock with extremely tiny ATR where fees eat > 25% of risk is rejected."""
        # Price 100, ATR is only 0.1 (0.1% daily move)
        # Round trip fees on ₹100 ~ ₹0.15 - ₹0.20
        # Required SL for cost_R <= 0.25 is approx 0.8%, but ATR is only 0.1%
        is_viable, req_sl, max_allowed = check_fee_viability(
            price=100.0,
            atr=0.10,
            max_cost_r=0.25,
            fee_viability_k=settings.FEE_VIABILITY_K,
        )
        assert is_viable is False
        assert req_sl > max_allowed

    def test_viable_liquid_stock_accepted(self) -> None:
        """Liquid stock with healthy ATR (e.g. HAL at ₹4600, ATR ₹55) passes."""
        is_viable, req_sl, max_allowed = check_fee_viability(
            price=4600.0,
            atr=55.0,  # ~1.2% ATR
            max_cost_r=0.25,
            fee_viability_k=settings.FEE_VIABILITY_K,
        )
        assert is_viable is True
        assert req_sl <= max_allowed


class TestPhaseC5OptimizerBoundsLockdown:
    """C5: Optimizer bounds lockdown & RR >= 2.0 constraint."""

    def test_locked_parameter_bounds(self) -> None:
        opt = BoundedOptimizer()

        # confidence_threshold must be [0.45, 0.85]
        lo_c, hi_c = opt.get_bounds("confidence_threshold")
        assert lo_c == 0.45
        assert hi_c == 0.85

        # sl_multiplier must be [0.8, 2.5]
        lo_s, hi_s = opt.get_bounds("sl_multiplier")
        assert lo_s == 0.8
        assert hi_s == 2.5

        # tp_multiplier must be [1.6, 5.0]
        lo_t, hi_t = opt.get_bounds("tp_multiplier")
        assert lo_t == 1.6
        assert hi_t == 5.0

    def test_constraint_checker_enforces_rr_ge_2(self) -> None:
        checker = ConstraintChecker()

        # Valid RR: SL 1.0, TP 2.5 (RR = 2.5 >= 2.0)
        violations = checker.check({"sl_multiplier": 1.0, "tp_multiplier": 2.5})
        assert len(violations) == 0

        # Invalid RR: SL 1.5, TP 2.0 (RR = 1.33 < 2.0)
        violations_invalid = checker.check({"sl_multiplier": 1.5, "tp_multiplier": 2.0})
        assert len(violations_invalid) > 0
        assert any("rr_ge_2" in v for v in violations_invalid)

    def test_grid_optimizer_pairs_all_rr_ge_2(self) -> None:
        opt = GridOptimizer()
        for atr, rr in opt.pairs:
            assert rr >= 2.0, f"Grid pair ({atr}, {rr}) violates RR >= 2.0 requirement"
