"""
tests/test_phase3_analysis.py — Phase 3 Security Gate & Analysis Test Suite.

Security gate criteria from Phases.md:
1. Symbols/sectors only from the instruments table — injection test: crafted
   symbol string never reaches SQL or shell.
2. Stale-data test: >2 missed candles → agent output marked invalid and cycle
   skipped with alert.

Additional tests:
3. Indicator math: ATR, EMA, VWAP, RSI exact benchmark checks.
4. Regime classification under controlled scenarios.
5. Sector ranking: only whitelisted sectors pass.
6. Affordability boundary: buying power correctly drops expensive symbols.
7. Config: SECTOR_REEVAL_MIN can be changed between 1 and 1440; rejects invalids.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import pytest

from core.analysis.indicators import (
    DonchianBand,
    atr,
    atr_bands,
    compute_snapshot,
    donchian,
    ema,
    rsi,
    vwap,
)
from core.analysis.regime import RegimeClassifier, RegimeSnapshot
from core.analysis.screener import RejectedSymbol, ScreenedSymbol, ScreenerResult, SymbolScreener
from core.analysis.sector import SectorRanker


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _rising_closes(n: int = 60, start: float = 100.0, step: float = 0.5) -> list[float]:
    return [start + i * step for i in range(n)]


def _falling_closes(n: int = 60, start: float = 130.0, step: float = 0.5) -> list[float]:
    return [start - i * step for i in range(n)]


def _flat_closes(n: int = 60, val: float = 100.0) -> list[float]:
    return [val] * n


def _highs_lows(closes: list[float], spread: float = 2.0) -> tuple[list[float], list[float]]:
    return [c + spread for c in closes], [c - spread for c in closes]


def _volumes(n: int, base: float = 1_000.0) -> list[float]:
    return [base] * n


# ─── 1. Indicator math benchmarks ────────────────────────────────────────────

class TestIndicatorMath:
    """Exact numeric benchmarks against hand-computed values."""

    def test_ema_period_3_simple_case(self) -> None:
        # EMA(3) seed = avg([10, 11, 12]) = 11
        # k = 2/(3+1) = 0.5
        # EMA(13) = 13*0.5 + 11*0.5 = 12.0
        closes = [10.0, 11.0, 12.0, 13.0]
        result = ema(closes, period=3)
        assert result == pytest.approx(12.0, abs=1e-6)

    def test_ema_requires_enough_bars(self) -> None:
        with pytest.raises(ValueError):
            ema([1.0, 2.0], period=5)

    def test_atr_constant_bars(self) -> None:
        # With identical bars, TR = H-L = 2 on every bar, so ATR = 2
        n = 20
        h = [102.0] * n
        l = [98.0] * n
        c = [100.0] * n
        result = atr(h, l, c, period=14)
        assert result == pytest.approx(4.0, abs=1e-6)

    def test_atr_requires_period_plus_one(self) -> None:
        with pytest.raises(ValueError):
            atr([1.0] * 5, [0.9] * 5, [0.95] * 5, period=14)

    def test_rsi_all_gains_returns_100(self) -> None:
        # All up moves → avg_loss = 0 → RSI = 100
        closes = list(range(1, 20))  # 19 values, 18 deltas (all +1)
        result = rsi([float(c) for c in closes], period=14)
        assert result == pytest.approx(100.0, abs=1e-6)

    def test_rsi_all_losses_returns_0(self) -> None:
        closes = [float(20 - i) for i in range(20)]
        result = rsi(closes, period=14)
        assert result == pytest.approx(0.0, abs=1e-6)

    def test_vwap_uniform_price_volume(self) -> None:
        # Uniform prices → VWAP = typical price = (H+L+C)/3 = (102+98+100)/3 = 100
        n = 10
        h = [102.0] * n
        l = [98.0] * n
        c = [100.0] * n
        v = [1000.0] * n
        result = vwap(h, l, c, v)
        assert result == pytest.approx(100.0, abs=1e-6)

    def test_vwap_zero_volume_raises(self) -> None:
        with pytest.raises(ValueError, match="volume is zero"):
            vwap([100.0], [98.0], [99.0], [0.0])

    def test_donchian_basic(self) -> None:
        highs = list(range(100, 120))   # 100..119
        lows  = list(range(90, 110))    # 90..109
        band = donchian(highs, lows, period=20)
        assert band.upper == pytest.approx(119.0)
        assert band.lower == pytest.approx(90.0)
        assert band.mid == pytest.approx(104.5)

    def test_compute_snapshot_requires_51_bars(self) -> None:
        with pytest.raises(ValueError, match="51 bars"):
            compute_snapshot("TEST", [1.0] * 30, [0.9] * 30, [0.95] * 30, [100.0] * 30)

    def test_compute_snapshot_returns_correct_fields(self) -> None:
        n = 60
        closes = _rising_closes(n)
        highs, lows = _highs_lows(closes)
        volumes = _volumes(n)
        snap = compute_snapshot("INFY", highs, lows, closes, volumes)
        assert snap.symbol == "INFY"
        assert snap.ema_9 > 0
        assert snap.ema_21 > 0
        assert snap.ema_50 > 0
        assert 0 <= snap.rsi_14 <= 100
        assert snap.atr_14 > 0
        assert snap.atr_pct > 0
        assert snap.vwap > 0
        assert isinstance(snap.donchian, DonchianBand)


# ─── 2. Regime classification ─────────────────────────────────────────────────

class TestRegimeClassifier:
    """Controlled-scenario regime classification."""

    def _make_snapshots(
        self,
        n: int,
        ema9: float,
        ema21: float,
        ema50: float,
        last_close: float,
        vwap_val: float,
        atr_pct: float,
    ):
        """Build a list of identical synthetic TechnicalSnapshot objects."""
        from core.analysis.indicators import TechnicalSnapshot, DonchianBand
        return [
            TechnicalSnapshot(
                symbol=f"SYM{i}",
                ema_9=ema9,
                ema_21=ema21,
                ema_50=ema50,
                rsi_14=55.0,
                atr_14=atr_pct * last_close / 100,
                atr_pct=atr_pct,
                vwap=vwap_val,
                donchian=DonchianBand(upper=last_close + 5, lower=last_close - 5, mid=last_close),
                last_close=last_close,
            )
            for i in range(n)
        ]

    def test_bullish_trend_classification(self) -> None:
        snaps = self._make_snapshots(
            n=6, ema9=110.0, ema21=105.0, ema50=100.0,
            last_close=115.0, vwap_val=112.0, atr_pct=0.8,
        )
        clf = RegimeClassifier()
        result = clf.classify(snaps)
        assert result.regime_label == "BULLISH_TREND"
        assert result.volatility_regime == "NORMAL_VOL"
        assert result.trend_regime == "TRENDING_UP"

    def test_bearish_trend_classification(self) -> None:
        snaps = self._make_snapshots(
            n=6, ema9=90.0, ema21=95.0, ema50=100.0,
            last_close=85.0, vwap_val=92.0, atr_pct=0.8,
        )
        clf = RegimeClassifier()
        result = clf.classify(snaps)
        assert result.regime_label == "BEARISH_TREND"
        assert result.trend_regime == "TRENDING_DOWN"

    def test_high_volatility_classification(self) -> None:
        snaps = self._make_snapshots(
            n=6, ema9=100.0, ema21=100.0, ema50=100.0,
            last_close=100.0, vwap_val=100.0, atr_pct=2.0,
        )
        clf = RegimeClassifier()
        result = clf.classify(snaps)
        assert result.volatility_regime == "HIGH_VOL"
        assert result.regime_label in ("HIGH_VOLATILITY", "RISK_OFF")

    def test_risk_off_when_high_vol_and_bearish(self) -> None:
        snaps = self._make_snapshots(
            n=6, ema9=90.0, ema21=95.0, ema50=100.0,
            last_close=85.0, vwap_val=92.0, atr_pct=2.0,
        )
        clf = RegimeClassifier()
        result = clf.classify(snaps)
        assert result.regime_label == "RISK_OFF"

    def test_choppy_range_when_mixed(self) -> None:
        from core.analysis.indicators import TechnicalSnapshot, DonchianBand
        # Half bullish, half bearish → no quorum → RANGING
        bull = [
            TechnicalSnapshot("B", 110, 105, 100, 55, 0.8, 0.8, 112,
                              DonchianBand(120, 100, 110), 115)
            for _ in range(3)
        ]
        bear = [
            TechnicalSnapshot("S", 90, 95, 100, 45, 0.8, 0.8, 92,
                              DonchianBand(95, 80, 87.5), 85)
            for _ in range(3)
        ]
        clf = RegimeClassifier()
        result = clf.classify(bull + bear)
        assert result.trend_regime == "RANGING"
        assert result.regime_label == "CHOPPY_RANGE"

    def test_empty_snapshots_raises(self) -> None:
        clf = RegimeClassifier()
        with pytest.raises(ValueError):
            clf.classify([])

    def test_symbol_field_inference_and_explicit_assignment(self) -> None:
        snaps = self._make_snapshots(
            n=1, ema9=110.0, ema21=105.0, ema50=100.0, last_close=115.0, vwap_val=112.0, atr_pct=0.8
        )
        assert snaps[0].symbol == "SYM0"

        clf = RegimeClassifier(debounce_n=1)
        res_inferred = clf.classify(snaps)
        assert res_inferred.symbol == "SYM0"
        assert res_inferred.metrics["symbol"] == "SYM0"

        res_explicit = clf.classify(snaps, symbol="TCS")
        assert res_explicit.symbol == "TCS"
        assert res_explicit.metrics["symbol"] == "TCS"

    def test_regime_debounce_requires_n_consecutive_ticks(self) -> None:
        bull_snaps = self._make_snapshots(
            n=6, ema9=110.0, ema21=105.0, ema50=100.0, last_close=115.0, vwap_val=112.0, atr_pct=0.8
        )
        bear_snaps = self._make_snapshots(
            n=6, ema9=90.0, ema21=95.0, ema50=100.0, last_close=85.0, vwap_val=92.0, atr_pct=0.8
        )

        clf = RegimeClassifier(debounce_n=3)

        # 1. Initial observation sets confirmed regime immediately
        res1 = clf.classify(bull_snaps)
        assert res1.regime_label == "BULLISH_TREND"
        assert res1.metrics["debounced"] is False

        # 2. First bearish tick — debounced: holds BULLISH_TREND
        res2 = clf.classify(bear_snaps)
        assert res2.regime_label == "BULLISH_TREND"
        assert res2.metrics["raw_regime_label"] == "BEARISH_TREND"
        assert res2.metrics["debounced"] is True
        assert res2.metrics["candidate_count"] == 1

        # 3. Second bearish tick — debounced: holds BULLISH_TREND
        res3 = clf.classify(bear_snaps)
        assert res3.regime_label == "BULLISH_TREND"
        assert res3.metrics["debounced"] is True
        assert res3.metrics["candidate_count"] == 2

        # 4. Third consecutive bearish tick — switch confirmed to BEARISH_TREND
        res4 = clf.classify(bear_snaps)
        assert res4.regime_label == "BEARISH_TREND"
        assert res4.metrics["debounced"] is False
        assert res4.metrics["candidate_count"] == 0

    def test_regime_debounce_glitch_resets_candidate(self) -> None:
        bull_snaps = self._make_snapshots(
            n=6, ema9=110.0, ema21=105.0, ema50=100.0, last_close=115.0, vwap_val=112.0, atr_pct=0.8
        )
        bear_snaps = self._make_snapshots(
            n=6, ema9=90.0, ema21=95.0, ema50=100.0, last_close=85.0, vwap_val=92.0, atr_pct=0.8
        )

        clf = RegimeClassifier(debounce_n=3)
        clf.classify(bull_snaps)

        # 2 bearish ticks
        clf.classify(bear_snaps)
        res_bear2 = clf.classify(bear_snaps)
        assert res_bear2.metrics["candidate_count"] == 2
        assert res_bear2.regime_label == "BULLISH_TREND"

        # 1 tick returns to confirmed BULLISH_TREND -> resets candidate counter
        res_reset = clf.classify(bull_snaps)
        assert res_reset.regime_label == "BULLISH_TREND"
        assert res_reset.metrics["candidate_count"] == 0
        assert res_reset.metrics["candidate_regime"] is None

        # Next bearish tick starts over at count 1
        res_bear_again = clf.classify(bear_snaps)
        assert res_bear_again.regime_label == "BULLISH_TREND"
        assert res_bear_again.metrics["candidate_count"] == 1

    def test_regime_debounce_independent_per_symbol(self) -> None:
        bull_snaps = self._make_snapshots(
            n=1, ema9=110.0, ema21=105.0, ema50=100.0, last_close=115.0, vwap_val=112.0, atr_pct=0.8
        )
        bear_snaps = self._make_snapshots(
            n=1, ema9=90.0, ema21=95.0, ema50=100.0, last_close=85.0, vwap_val=92.0, atr_pct=0.8
        )

        clf = RegimeClassifier(debounce_n=3)

        # RELIANCE is bullish
        res_rel = clf.classify(bull_snaps, symbol="RELIANCE")
        assert res_rel.regime_label == "BULLISH_TREND"
        assert res_rel.symbol == "RELIANCE"

        # INFY is bearish
        res_infy = clf.classify(bear_snaps, symbol="INFY")
        assert res_infy.regime_label == "BEARISH_TREND"
        assert res_infy.symbol == "INFY"

        # They have independent states and do not interfere
        res_rel2 = clf.classify(bull_snaps, symbol="RELIANCE")
        assert res_rel2.regime_label == "BULLISH_TREND"

    def test_regime_snapshot_serialization_with_symbol(self) -> None:
        snap = RegimeSnapshot(
            ts="2026-11-12T10:00:00Z",
            regime_label="BULLISH_TREND",
            volatility_regime="LOW_VOL",
            trend_regime="TRENDING_UP",
            metrics={"test": 1},
            symbol="HDFCBANK",
        )
        d = snap.to_dict()
        assert d["symbol"] == "HDFCBANK"

        restored = RegimeSnapshot.from_dict(d)
        assert restored.symbol == "HDFCBANK"
        assert restored.regime_label == "BULLISH_TREND"

        # Backwards compatibility when symbol missing in dict
        del d["symbol"]
        restored_legacy = RegimeSnapshot.from_dict(d)
        assert restored_legacy.symbol is None


# ─── 3. Sector ranker — whitelist enforcement ─────────────────────────────────

class TestSectorRanker:
    """Sector scores and whitelist enforcement."""

    def _metrics(self, sector: str, ret: float = 1.0, vol: float = 1000.0) -> dict:
        return {"sector": sector, "return_pct": ret, "volume": vol, "avg_volume": 500.0}

    def test_unknown_sector_silently_dropped(self) -> None:
        ranker = SectorRanker()
        metrics = {
            "INFY": self._metrics("IT", ret=1.5),
            "TCS": self._metrics("IT", ret=1.2),
            "BAD_SYM": self._metrics("INJECTED_SECTOR", ret=99.0),  # not in whitelist
        }
        result = ranker.rank(
            symbol_metrics=metrics,
            allowed_sectors={"IT"},
            regime_label="BULLISH_TREND",
        )
        # Only IT sector should appear
        assert all(e.sector in {"IT"} for e in result.entries)
        assert len(result.entries) == 1

    def test_highest_scoring_sector_chosen(self) -> None:
        ranker = SectorRanker()
        metrics = {
            "INFY": self._metrics("IT", ret=2.0),
            "TCS": self._metrics("IT", ret=1.8),
            "RELIANCE": self._metrics("ENERGY", ret=0.5),
        }
        result = ranker.rank(
            symbol_metrics=metrics,
            allowed_sectors={"IT", "ENERGY"},
            regime_label="BULLISH_TREND",
        )
        assert result.chosen_sector == "IT"
        assert result.entries[0].rank == 1

    def test_bullish_regime_sets_long_bias(self) -> None:
        ranker = SectorRanker()
        metrics = {"INFY": self._metrics("IT")}
        result = ranker.rank(
            symbol_metrics=metrics,
            allowed_sectors={"IT"},
            regime_label="BULLISH_TREND",
        )
        assert result.chosen_bias == "LONG"

    def test_bearish_regime_sets_short_bias(self) -> None:
        ranker = SectorRanker()
        metrics = {"INFY": self._metrics("IT")}
        result = ranker.rank(
            symbol_metrics=metrics,
            allowed_sectors={"IT"},
            regime_label="BEARISH_TREND",
        )
        assert result.chosen_bias == "SHORT"

    def test_no_valid_sectors_raises(self) -> None:
        ranker = SectorRanker()
        metrics = {"BAD": self._metrics("HACK")}
        with pytest.raises(ValueError):
            ranker.rank(
                symbol_metrics=metrics,
                allowed_sectors={"IT"},
                regime_label="BULLISH_TREND",
            )

    def test_sector_reeval_interval_in_ranking(self) -> None:
        ranker = SectorRanker()
        metrics = {"INFY": self._metrics("IT")}
        result = ranker.rank(
            symbol_metrics=metrics,
            allowed_sectors={"IT"},
            regime_label="BULLISH_TREND",
            reeval_interval_min=15,
        )
        assert result.reeval_interval_min == 15


# ─── 4. Security Gate 1: Symbol injection defense ────────────────────────────

class TestSymbolInjectionDefense:
    """
    Security Gate 1: crafted symbol strings that attempt SQL injection,
    shell injection, or whitelist bypass must all be rejected before any
    DB query or downstream processing.
    """

    WHITELIST = {
        "INFY": {"sector": "IT", "lot_size": 1, "tick_size": 0.05},
        "RELIANCE": {"sector": "ENERGY", "lot_size": 1, "tick_size": 0.05},
    }

    NOW = datetime.now(timezone.utc)

    def _candidate(self, symbol: str) -> dict:
        return {
            "symbol": symbol,
            "price": 100.0,
            "last_candle_ts": self.NOW - timedelta(seconds=60),
            "volume": 5000.0,
            "avg_volume": 3000.0,
            "return_pct": 1.0,
        }

    def test_sql_injection_string_rejected(self) -> None:
        screener = SymbolScreener(top_n=10)
        result = screener.screen(
            candidates=[self._candidate("' OR 1=1; --")],
            instruments_whitelist=self.WHITELIST,
            available_cash=50_000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert len(result.shortlist) == 0
        assert any(r.reason == "invalid_format" for r in result.rejected)

    def test_drop_table_injection_rejected(self) -> None:
        screener = SymbolScreener(top_n=10)
        result = screener.screen(
            candidates=[self._candidate("'; DROP TABLE instruments; --")],
            instruments_whitelist=self.WHITELIST,
            available_cash=50_000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert len(result.shortlist) == 0
        assert any(r.reason == "invalid_format" for r in result.rejected)

    def test_shell_injection_rejected(self) -> None:
        screener = SymbolScreener(top_n=10)
        result = screener.screen(
            candidates=[self._candidate("$(rm -rf /)")],
            instruments_whitelist=self.WHITELIST,
            available_cash=50_000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert len(result.shortlist) == 0
        assert any(r.reason == "invalid_format" for r in result.rejected)

    def test_path_traversal_rejected(self) -> None:
        screener = SymbolScreener(top_n=10)
        result = screener.screen(
            candidates=[self._candidate("../../../etc/passwd")],
            instruments_whitelist=self.WHITELIST,
            available_cash=50_000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert len(result.shortlist) == 0
        assert any(r.reason == "invalid_format" for r in result.rejected)

    def test_valid_symbol_not_in_whitelist_rejected(self) -> None:
        screener = SymbolScreener(top_n=10)
        result = screener.screen(
            candidates=[self._candidate("HDFCBANK")],  # valid format, not in whitelist
            instruments_whitelist=self.WHITELIST,
            available_cash=50_000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert len(result.shortlist) == 0
        assert any(r.reason == "not_in_instruments" for r in result.rejected)

    def test_whitelisted_symbol_passes(self) -> None:
        screener = SymbolScreener(top_n=10)
        result = screener.screen(
            candidates=[self._candidate("INFY")],
            instruments_whitelist=self.WHITELIST,
            available_cash=50_000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert len(result.shortlist) == 1
        assert result.shortlist[0].symbol == "INFY"


# ─── 5. Security Gate 2: Stale data guard ────────────────────────────────────

class TestStaleDataGuard:
    """
    Security Gate 2: >2 missed candles → symbol marked invalid and excluded.
    Candle interval = 300s (5 min); threshold = 2 bars = 600s.
    """

    WHITELIST = {
        "INFY": {"sector": "IT", "lot_size": 1, "tick_size": 0.05},
        "TCS": {"sector": "IT", "lot_size": 1, "tick_size": 0.05},
    }

    def test_stale_symbol_excluded_from_shortlist(self) -> None:
        screener = SymbolScreener(top_n=10, stale_threshold_bars=2, interval_seconds=300)
        stale_ts = datetime.now(timezone.utc) - timedelta(seconds=700)  # 11+ min ago
        result = screener.screen(
            candidates=[{
                "symbol": "INFY",
                "price": 1500.0,
                "last_candle_ts": stale_ts,
                "volume": 5000.0,
                "avg_volume": 3000.0,
                "return_pct": 0.5,
            }],
            instruments_whitelist=self.WHITELIST,
            available_cash=100_000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert len(result.shortlist) == 0
        assert any(r.reason == "stale_data" for r in result.rejected)

    def test_fresh_symbol_passes_staleness_check(self) -> None:
        screener = SymbolScreener(top_n=10, stale_threshold_bars=2, interval_seconds=300)
        fresh_ts = datetime.now(timezone.utc) - timedelta(seconds=60)
        result = screener.screen(
            candidates=[{
                "symbol": "INFY",
                "price": 1500.0,
                "last_candle_ts": fresh_ts,
                "volume": 5000.0,
                "avg_volume": 3000.0,
                "return_pct": 0.5,
            }],
            instruments_whitelist=self.WHITELIST,
            available_cash=100_000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert len(result.shortlist) == 1
        assert result.shortlist[0].symbol == "INFY"

    def test_exactly_at_threshold_excluded(self) -> None:
        """At exactly 2×interval the symbol is stale (> not >=, so 2×interval+1s is stale)."""
        screener = SymbolScreener(top_n=10, stale_threshold_bars=2, interval_seconds=300)
        stale_ts = datetime.now(timezone.utc) - timedelta(seconds=601)
        result = screener.screen(
            candidates=[{
                "symbol": "TCS",
                "price": 3500.0,
                "last_candle_ts": stale_ts,
                "volume": 2000.0,
                "avg_volume": 1500.0,
                "return_pct": 0.1,
            }],
            instruments_whitelist=self.WHITELIST,
            available_cash=100_000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert any(r.reason == "stale_data" for r in result.rejected)


# ─── 6. Affordability boundary ───────────────────────────────────────────────

class TestAffordabilityFilter:
    """Correct buying power computation and symbol filtering."""

    WHITELIST = {
        "CHEAP": {"sector": "IT", "lot_size": 1, "tick_size": 0.05},
        "EXPENSIVE": {"sector": "IT", "lot_size": 1, "tick_size": 0.05},
    }

    NOW = datetime.now(timezone.utc)

    def _candidate(self, symbol: str, price: float) -> dict:
        return {
            "symbol": symbol,
            "price": price,
            "last_candle_ts": self.NOW - timedelta(seconds=60),
            "volume": 5000.0,
            "avg_volume": 3000.0,
            "return_pct": 0.5,
        }

    def test_expensive_symbol_rejected(self) -> None:
        """Cash=1000, leverage=5x → buying_power=5000. Symbol priced at 6000 → rejected."""
        screener = SymbolScreener(top_n=10)
        result = screener.screen(
            candidates=[self._candidate("EXPENSIVE", 6000.0)],
            instruments_whitelist=self.WHITELIST,
            available_cash=1000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert len(result.shortlist) == 0
        assert any(r.reason == "unaffordable" for r in result.rejected)

    def test_affordable_symbol_passes(self) -> None:
        """Cash=1000, leverage=5x → buying_power=5000. Symbol at 100 → passes."""
        screener = SymbolScreener(top_n=10)
        result = screener.screen(
            candidates=[self._candidate("CHEAP", 100.0)],
            instruments_whitelist=self.WHITELIST,
            available_cash=1000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert len(result.shortlist) == 1

    def test_lot_size_multiplies_cost(self) -> None:
        """Symbol at ₹2000 with lot_size=3 → cost=6000 > buying_power=5000 → rejected."""
        whitelist = {"LOTTEST": {"sector": "IT", "lot_size": 3, "tick_size": 0.05}}
        screener = SymbolScreener(top_n=10)
        result = screener.screen(
            candidates=[self._candidate("LOTTEST", 2000.0)],
            instruments_whitelist=whitelist,
            available_cash=1000.0,
            max_leverage=5.0,
            chosen_sector="IT",
        )
        assert any(r.reason == "unaffordable" for r in result.rejected)


# ─── 7. Config: SECTOR_REEVAL_MIN validation ─────────────────────────────────

class TestSectorReevalConfig:
    """SECTOR_REEVAL_MIN can be 1-1440; validator rejects out-of-range values."""

    def test_default_is_30(self) -> None:
        from config import settings
        assert settings.SECTOR_REEVAL_MIN == 30

    def test_valid_range_accepted(self) -> None:
        from pydantic import ValidationError
        from config import Settings
        # 15 minutes should be accepted
        s = Settings(SECTOR_REEVAL_MIN=15)  # type: ignore[call-arg]
        assert s.SECTOR_REEVAL_MIN == 15

    def test_zero_rejected(self) -> None:
        from pydantic import ValidationError
        from config import Settings
        with pytest.raises((ValidationError, ValueError)):
            Settings(SECTOR_REEVAL_MIN=0)  # type: ignore[call-arg]

    def test_1441_rejected(self) -> None:
        from pydantic import ValidationError
        from config import Settings
        with pytest.raises((ValidationError, ValueError)):
            Settings(SECTOR_REEVAL_MIN=1441)  # type: ignore[call-arg]

    def test_1_accepted(self) -> None:
        from config import Settings
        s = Settings(SECTOR_REEVAL_MIN=1)  # type: ignore[call-arg]
        assert s.SECTOR_REEVAL_MIN == 1

    def test_1440_accepted(self) -> None:
        from config import Settings
        s = Settings(SECTOR_REEVAL_MIN=1440)  # type: ignore[call-arg]
        assert s.SECTOR_REEVAL_MIN == 1440
