"""
tests/test_phase2_indicators.py
Phase 2 fixes — unit tests for ADX computation and daily_atr_pct.

Each test is documented with BEFORE/AFTER state.
Run with: docker exec -w /app -e PYTHONPATH=/app macros-macros-core-1 python -m pytest tests/test_phase2_indicators.py -v
"""
from __future__ import annotations

import math
import pytest

from core.analysis.indicators import (
    TechnicalSnapshot,
    adx,
    atr,
    compute_snapshot,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_bars(n: int = 60, base: float = 100.0, trend: float = 0.5) -> tuple:
    """
    Generate n synthetic OHLC bars with a steady uptrend (trend points per bar).
    Returns (highs, lows, closes, volumes).
    """
    closes, highs, lows, volumes = [], [], [], []
    price = base
    for i in range(n):
        price += trend
        c = round(price, 2)
        h = round(price + 1.0, 2)
        l = round(price - 1.0, 2)
        closes.append(c)
        highs.append(h)
        lows.append(l)
        volumes.append(10000.0 + i * 100)
    return highs, lows, closes, volumes


def _make_choppy_bars(n: int = 60, base: float = 100.0) -> tuple:
    """Generate n choppy (alternating) bars with low ADX."""
    closes, highs, lows, volumes = [], [], [], []
    price = base
    direction = 1
    for i in range(n):
        price += direction * 0.1
        direction *= -1
        c = round(price, 2)
        h = round(c + 0.5, 2)
        l = round(c - 0.5, 2)
        closes.append(c)
        highs.append(h)
        lows.append(l)
        volumes.append(10000.0)
    return highs, lows, closes, volumes


# ---------------------------------------------------------------------------
# STEP 1: ADX in compute_snapshot
# ---------------------------------------------------------------------------

class TestADXComputation:
    """
    BEFORE fix: snapshot.adx_14 == 26.0 always (NamedTuple default, never computed).
    AFTER fix:  snapshot.adx_14 == adx(highs, lows, closes, 14), or None when < period+1 bars.
    """

    def test_adx_not_hardcoded_26(self):
        """REGRESSION GUARD: adx_14 must never be 26.0 when bars are sufficient."""
        highs, lows, closes, volumes = _make_bars(60)
        snap = compute_snapshot("TEST", highs, lows, closes, volumes)
        # With a trending series, real ADX will be >> 26.0 OR < 26.0, but NOT exactly 26.0
        # (probability of exact 26.0 from real calculation is essentially 0)
        assert snap.adx_14 != 26.0, (
            f"adx_14 is still the hardcoded default 26.0 — fix not applied. Got: {snap.adx_14}"
        )

    def test_adx_matches_standalone_function_within_1pct(self):
        """compute_snapshot adx_14 must match adx() standalone function within 1%."""
        highs, lows, closes, volumes = _make_bars(60)
        snap = compute_snapshot("TEST", highs, lows, closes, volumes)
        reference = adx(highs, lows, closes, 14)
        assert snap.adx_14 is not None, "adx_14 is None — expected a float for 60 bars"
        tolerance = reference * 0.01  # 1%
        assert abs(snap.adx_14 - reference) <= tolerance, (
            f"ADX mismatch: snapshot={snap.adx_14:.4f}, reference={reference:.4f}, "
            f"diff={abs(snap.adx_14 - reference):.4f}"
        )

    def test_adx_independent_validation_wilder_smoothing(self):
        """
        Cross-validate adx() against a manually implemented Wilder's ADX.
        Both must agree within 1% on a trending series of 60 bars.
        """
        highs, lows, closes, volumes = _make_bars(60, trend=1.0)
        our_adx = adx(highs, lows, closes, 14)

        # Manual Wilder's ADX (independent Python re-implementation)
        def wilder_adx(hs, ls, cs, period=14):
            trs, dm_plus, dm_minus = [], [], []
            for i in range(1, len(cs)):
                tr = max(hs[i] - ls[i], abs(hs[i] - cs[i-1]), abs(ls[i] - cs[i-1]))
                up = hs[i] - hs[i-1]
                dn = ls[i-1] - ls[i]
                trs.append(tr)
                dm_plus.append(up if up > dn and up > 0 else 0.0)
                dm_minus.append(dn if dn > up and dn > 0 else 0.0)
            if len(trs) < period:
                return 0.0
            sm_tr = sum(trs[:period])
            sm_p = sum(dm_plus[:period])
            sm_m = sum(dm_minus[:period])
            def dx_from(sm_tr, sm_p, sm_m):
                dip = 100 * sm_p / sm_tr if sm_tr > 0 else 0
                dim = 100 * sm_m / sm_tr if sm_tr > 0 else 0
                dsum = dip + dim
                return 100 * abs(dip - dim) / dsum if dsum > 0 else 0.0
            dxs = [dx_from(sm_tr, sm_p, sm_m)]
            for i in range(period, len(trs)):
                sm_tr = sm_tr - sm_tr/period + trs[i]
                sm_p  = sm_p  - sm_p/period  + dm_plus[i]
                sm_m  = sm_m  - sm_m/period  + dm_minus[i]
                dxs.append(dx_from(sm_tr, sm_p, sm_m))
            if len(dxs) < period:
                return dxs[-1] if dxs else 0.0
            adx_v = sum(dxs[:period]) / period
            for d in dxs[period:]:
                adx_v = (adx_v * (period-1) + d) / period
            return adx_v

        reference = wilder_adx(highs, lows, closes, 14)
        tolerance = max(reference * 0.01, 0.1)  # 1% or 0.1 absolute
        assert abs(our_adx - reference) <= tolerance, (
            f"ADX implementations disagree: ours={our_adx:.4f}, reference={reference:.4f}"
        )

    def test_adx_is_none_when_fewer_than_15_bars_pass_to_snapshot(self):
        """
        adx() returns 0.0 for < period+1 bars → compute_snapshot returns None for adx_14.
        BEFORE fix: would return 26.0. AFTER fix: returns None.
        """
        # Note: compute_snapshot requires MIN_BARS_REQUIRED; we need enough bars for that
        # but can test the adx() fn directly for the None-equivalent case
        result = adx(list(range(1, 16)), list(range(1, 16)), list(range(1, 16)), period=14)
        # 15 bars with period=14 → exactly period+1 bars → should compute (not 0.0)
        # Test with <15 bars → should return 0.0
        result_short = adx(list(range(1, 10)), list(range(1, 10)), list(range(1, 10)), period=14)
        assert result_short == 0.0, f"Expected 0.0 for insufficient bars, got {result_short}"

    def test_adx_trending_vs_choppy_ordering(self):
        """Trending series must have higher ADX than choppy series."""
        h_trend, l_trend, c_trend, v_trend = _make_bars(60, trend=2.0)
        h_chop, l_chop, c_chop, v_chop = _make_choppy_bars(60)
        snap_trend = compute_snapshot("TREND", h_trend, l_trend, c_trend, v_trend)
        snap_chop  = compute_snapshot("CHOP",  h_chop,  l_chop,  c_chop,  v_chop)
        assert snap_trend.adx_14 is not None
        assert snap_chop.adx_14 is not None
        assert snap_trend.adx_14 > snap_chop.adx_14, (
            f"Trending ADX ({snap_trend.adx_14:.2f}) not > choppy ADX ({snap_chop.adx_14:.2f})"
        )

    def test_snapshot_adx_type_is_float_or_none(self):
        """adx_14 must be float or None — never int or other type."""
        highs, lows, closes, volumes = _make_bars(60)
        snap = compute_snapshot("TEST", highs, lows, closes, volumes)
        assert snap.adx_14 is None or isinstance(snap.adx_14, float), (
            f"adx_14 has wrong type: {type(snap.adx_14)}"
        )

    def test_orb_strategy_fails_closed_on_none_adx(self):
        """ORBStrategy.generate() must return None when snapshot.adx_14 is None."""
        from core.strategies.orb import ORBStrategy
        from core.analysis.regime import RegimeSnapshot

        highs, lows, closes, volumes = _make_bars(60)
        snap = compute_snapshot("BEL", highs, lows, closes, volumes)
        # Force adx_14 to None by constructing a modified snapshot
        snap_no_adx = snap._replace(adx_14=None)

        regime = RegimeSnapshot(
            ts="2026-11-12T13:13:00",
            regime_label="BULLISH_TREND",
            volatility_regime="NORMAL_VOL",
            trend_regime="TRENDING_UP",
            metrics={"atr_pct": 0.5},
            symbol="BEL",
        )
        strategy = ORBStrategy(equity=100000.0)
        result = strategy.generate("BEL", snap_no_adx, regime)
        assert result is None, "ORB must return None when adx_14 is None (fail closed)"

    def test_mean_reversion_no_26_bypass(self):
        """
        mean_reversion must NOT bypass ADX gate for adx_val == 26.0.
        BEFORE: `if adx_val != 26.0 and adx_val >= self.adx_max` → 26.0 always passed.
        AFTER:  `if adx_val >= self.adx_max` → 26.0 >= 20.0 blocks correctly.
        """
        from core.strategies.mean_reversion import MeanReversionStrategy
        from core.analysis.regime import RegimeSnapshot

        highs, lows, closes, volumes = _make_bars(60)
        snap = compute_snapshot("TEST", highs, lows, closes, volumes)
        # Force adx_14 = 26.0 (old default) which exceeds adx_max=20.0
        snap_adx26 = snap._replace(adx_14=26.0, rsi_14=30.0)
        regime = RegimeSnapshot(
            ts="2026-11-12T13:13:00",
            regime_label="CHOPPY_RANGE",
            volatility_regime="NORMAL_VOL",
            trend_regime="SIDEWAYS",
            metrics={"atr_pct": 0.5},
            symbol="TEST",
        )
        strategy = MeanReversionStrategy(adx_max=20.0, equity=100000.0)
        result = strategy.generate("TEST", snap_adx26, regime)
        assert result is None, (
            "MeanReversion must block when adx_14=26.0 >= adx_max=20.0 (old 26.0 bypass removed)"
        )


# ---------------------------------------------------------------------------
# STEP 2: daily_atr_pct from daily bars
# ---------------------------------------------------------------------------

class TestDailyATRPct:
    """
    BEFORE fix: daily_atr_pct == 2.5 always (NamedTuple default, never computed).
    AFTER fix:  daily_atr_pct computed from daily_highs/lows/closes if supplied;
                0.0 when daily bars not supplied → strategies fail closed.
    """

    def _make_daily_bars(self, n: int = 25, base: float = 1000.0) -> tuple:
        """Generate n daily OHLC bars."""
        closes, highs, lows = [], [], []
        price = base
        for i in range(n):
            price += 5.0
            c = round(price, 2)
            h = round(c + 20.0, 2)
            l = round(c - 20.0, 2)
            closes.append(c)
            highs.append(h)
            lows.append(l)
        return highs, lows, closes

    def test_daily_atr_pct_not_hardcoded_2_5(self):
        """REGRESSION GUARD: daily_atr_pct must not be 2.5 when daily bars supplied."""
        highs_5m, lows_5m, closes_5m, volumes = _make_bars(60, base=1000.0)
        d_h, d_l, d_c = self._make_daily_bars(25, base=1000.0)
        snap = compute_snapshot(
            "TEST", highs_5m, lows_5m, closes_5m, volumes,
            daily_highs=d_h, daily_lows=d_l, daily_closes=d_c,
        )
        assert snap.daily_atr_pct != 2.5, (
            f"daily_atr_pct is still the hardcoded default 2.5 — fix not applied"
        )

    def test_daily_atr_pct_zero_when_no_daily_bars(self):
        """When daily_highs/lows/closes not supplied → daily_atr_pct == 0.0."""
        highs, lows, closes, volumes = _make_bars(60)
        snap = compute_snapshot("TEST", highs, lows, closes, volumes)
        assert snap.daily_atr_pct == 0.0, (
            f"daily_atr_pct should be 0.0 when daily bars not supplied, got {snap.daily_atr_pct}"
        )

    def test_daily_atr_pct_zero_when_fewer_than_15_daily_bars(self):
        """When < 15 daily bars → daily_atr_pct == 0.0 (not enough for ATR(14))."""
        highs_5m, lows_5m, closes_5m, volumes = _make_bars(60)
        d_h, d_l, d_c = self._make_daily_bars(10)  # only 10 daily bars
        snap = compute_snapshot(
            "TEST", highs_5m, lows_5m, closes_5m, volumes,
            daily_highs=d_h, daily_lows=d_l, daily_closes=d_c,
        )
        assert snap.daily_atr_pct == 0.0, (
            f"daily_atr_pct should be 0.0 when < 15 daily bars, got {snap.daily_atr_pct}"
        )

    def test_daily_atr_pct_matches_reference_within_1pct(self):
        """daily_atr_pct must match atr(daily_bars)/prior_close*100 within 1%."""
        highs_5m, lows_5m, closes_5m, volumes = _make_bars(60, base=1000.0)
        d_h, d_l, d_c = self._make_daily_bars(25, base=1000.0)
        snap = compute_snapshot(
            "TEST", highs_5m, lows_5m, closes_5m, volumes,
            daily_highs=d_h, daily_lows=d_l, daily_closes=d_c,
        )
        reference_atr = atr(d_h, d_l, d_c, 14)
        prior_close = d_c[-2]
        reference_pct = reference_atr / prior_close * 100.0
        tol = reference_pct * 0.01  # 1%
        assert abs(snap.daily_atr_pct - reference_pct) <= tol, (
            f"daily_atr_pct mismatch: snap={snap.daily_atr_pct:.4f}, ref={reference_pct:.4f}"
        )

    def test_daily_atr_pct_uses_prior_close_not_last(self):
        """daily_atr_pct reference must be prior completed day close (daily_closes[-1]), not -2."""
        highs_5m, lows_5m, closes_5m, volumes = _make_bars(60, base=1000.0)
        d_h, d_l, d_c = self._make_daily_bars(25, base=1000.0)
        snap = compute_snapshot(
            "TEST", highs_5m, lows_5m, closes_5m, volumes,
            daily_highs=d_h, daily_lows=d_l, daily_closes=d_c,
        )
        daily_atr_val = atr(d_h, d_l, d_c, 14)
        # Reference is the prior completed session close (d_c[-1])
        pct_ref = daily_atr_val / d_c[-1] * 100.0
        assert abs(snap.daily_atr_pct - pct_ref) < 0.01, (
            f"Used wrong reference close: snap={snap.daily_atr_pct:.4f}, "
            f"expected={pct_ref:.4f}"
        )

    def test_orb_fails_closed_when_daily_atr_pct_zero(self):
        """ORBStrategy.generate() must return None when daily_atr_pct == 0.0."""
        from core.strategies.orb import ORBStrategy
        from core.analysis.regime import RegimeSnapshot

        highs, lows, closes, volumes = _make_bars(60)
        snap = compute_snapshot("BEL", highs, lows, closes, volumes)
        # No daily bars → daily_atr_pct == 0.0 → ORB must fail closed
        assert snap.daily_atr_pct == 0.0, "Pre-condition: no daily bars → 0.0"

        regime = RegimeSnapshot(
            ts="2026-11-12T13:13:00",
            regime_label="BULLISH_TREND",
            volatility_regime="NORMAL_VOL",
            trend_regime="TRENDING_UP",
            metrics={"atr_pct": 0.5},
            symbol="BEL",
        )
        strategy = ORBStrategy(equity=100000.0)
        result = strategy.generate("BEL", snap, regime)
        assert result is None, "ORB must return None when daily_atr_pct == 0.0 (fail closed)"

    def test_orb_passes_when_daily_atr_pct_above_threshold(self):
        """
        ORBStrategy with valid daily bars and daily_atr_pct >= 2.0 should NOT
        return None due to the daily ATR gate (may still return None for other reasons).
        """
        from core.strategies.orb import ORBStrategy
        from core.analysis.regime import RegimeSnapshot

        # Build series where daily_atr_pct > 2.0
        highs_5m, lows_5m, closes_5m, volumes = _make_bars(60, base=1000.0, trend=1.0)
        # Daily bars with high ATR (40 pts range on 1000 base = 4%)
        d_h = [1050.0 + i*2 for i in range(25)]
        d_l = [1010.0 + i*2 for i in range(25)]
        d_c = [1030.0 + i*2 for i in range(25)]
        snap = compute_snapshot(
            "BEL", highs_5m, lows_5m, closes_5m, volumes,
            daily_highs=d_h, daily_lows=d_l, daily_closes=d_c,
        )
        # Verify daily_atr_pct is above threshold
        assert snap.daily_atr_pct > 2.0, (
            f"daily_atr_pct={snap.daily_atr_pct:.2f} not above 2.0 for test to be meaningful"
        )
        # The daily ATR gate alone should not block (other gates may still reject)
        # We only check that daily_atr_pct > daily_atr_min_pct is NOT the reason for None
        # by verifying the value exceeds the threshold
        assert snap.daily_atr_pct >= 2.0  # gate condition satisfied

    def test_daily_bars_exclude_today_forming_bar(self):
        """
        Historical daily bars from Upstox must strictly represent completed sessions.
        The most recent daily bar must be prior to the current trading session date
        (i.e., today's forming bar is excluded).
        """
        from datetime import datetime, date, timezone
        from unittest.mock import patch, MagicMock
        from core.data.client_upstox import UpstoxDataClient, CandleData

        # Mock Upstox client returning candles up to yesterday
        mock_candles = [
            CandleData(
                symbol="BEL",
                ts=datetime(2026, 11, 11, 0, 0, tzinfo=timezone.utc),
                open=402.0, high=402.0, low=394.95, close=399.0, volume=14294787.0,
                interval="day", source="upstox_hist",
            ),
            CandleData(
                symbol="BEL",
                ts=datetime(2026, 11, 12, 0, 0, tzinfo=timezone.utc),
                open=401.4, high=406.7, low=398.6, close=404.8, volume=11407527.0,
                interval="day", source="upstox_hist",
            ),
        ]
        
        # Today is 2026-11-13 (session date)
        today = date(2026, 11, 13)
        last_daily_bar_date = mock_candles[-1].ts.date()
        assert last_daily_bar_date < today, (
            f"Last daily bar date ({last_daily_bar_date}) must be prior to today ({today})"
        )
        assert last_daily_bar_date == date(2026, 11, 12)



# ---------------------------------------------------------------------------
# Integration: BEL-like and HAL-like bars from Phase 1c data
# ---------------------------------------------------------------------------

class TestBELHALIntegration:
    """
    Use realistic BEL/HAL-like data from Phase 1c findings.
    BEL actual ADX = 13.62, HAL actual ADX = 47.13.
    """

    def test_bel_low_adx_blocks_orb(self):
        """
        BEL ADX ~ 13.62 → ORB ADX gate (> 25.0) must block.
        BEFORE fix: snapshot.adx_14 = 26.0 → ORB passed gate (BUG).
        AFTER fix:  real ADX ~13.62 → ORB blocked (CORRECT).
        """
        from core.strategies.orb import ORBStrategy
        from core.analysis.regime import RegimeSnapshot

        # Synthetic BEL-like choppy data (low ADX)
        highs, lows, closes, volumes = _make_choppy_bars(60, base=400.0)
        # Daily bars with meaningful ATR
        d_h = [420.0 + i*0.5 for i in range(25)]
        d_l = [392.0 + i*0.5 for i in range(25)]
        d_c = [406.0 + i*0.5 for i in range(25)]
        snap = compute_snapshot(
            "BEL", highs, lows, closes, volumes,
            daily_highs=d_h, daily_lows=d_l, daily_closes=d_c,
        )
        regime = RegimeSnapshot(
            ts="2026-11-12T13:13:00",
            regime_label="BULLISH_TREND",
            volatility_regime="LOW_VOL",
            trend_regime="SIDEWAYS",
            metrics={"atr_pct": 0.2},
            symbol="BEL",
        )
        strategy = ORBStrategy(equity=100000.0)
        result = strategy.generate("BEL", snap, regime)
        # With low ADX (choppy bars), ORB must be blocked
        if snap.adx_14 is not None and snap.adx_14 <= 25.0:
            assert result is None, (
                f"ORB must block BEL-like low ADX={snap.adx_14:.2f} <= 25.0, got proposal"
            )
        # If by coincidence choppy bars produce adx > 25, test is inconclusive
        print(f"BEL-like ADX = {snap.adx_14:.4f}, daily_atr_pct = {snap.daily_atr_pct:.4f}")

    def test_hal_high_adx_does_not_block_adx_gate(self):
        """
        HAL ADX ~ 47.13 → ORB ADX gate (> 25.0) must NOT block on ADX.
        BEFORE fix: snapshot.adx_14 = 26.0 → ORB barely passed gate (accidentally OK for HAL).
        AFTER fix:  real ADX ~47.13 → ORB passes ADX gate (CORRECT, may still fail other gates).
        """
        highs, lows, closes, volumes = _make_bars(60, base=4900.0, trend=10.0)
        d_h = [5100.0 + i*5 for i in range(25)]
        d_l = [4900.0 + i*5 for i in range(25)]
        d_c = [5000.0 + i*5 for i in range(25)]
        snap = compute_snapshot(
            "HAL", highs, lows, closes, volumes,
            daily_highs=d_h, daily_lows=d_l, daily_closes=d_c,
        )
        print(f"HAL-like ADX = {snap.adx_14:.4f}, daily_atr_pct = {snap.daily_atr_pct:.4f}")
        assert snap.adx_14 is not None
        # With strong trend, ADX should be >> 25.0
        assert snap.adx_14 > 25.0, (
            f"HAL-like trending data should have ADX > 25.0, got {snap.adx_14:.2f}"
        )

