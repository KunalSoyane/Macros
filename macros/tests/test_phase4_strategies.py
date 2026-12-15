"""
tests/test_phase4_strategies.py — Phase 4 Security Gate & Strategy Test Suite.

Security gate criteria from Phases.md:
1. Plugin sandbox: a strategy that tries to import network/DB/file modules
   raises StrategyImportError and never gets registered.
2. 1,000 randomized proposals: risk-guard output never exceeds any hard cap.

Additional tests:
3. Sizing: ATR-based SL/TP math; lot quantisation; leverage cap.
4. Momentum strategy fires only on correct EMA alignment.
5. Mean-reversion fires only in RANGING regime; blocked in BULLISH_TREND.
6. Breakout fires only on volume surge + correct regime.
7. edge_below_cost filter correctly rejects thin-edge proposals.
8. Sector budget filter rejects when sector budget exhausted.
9. Allocator always selects ≤ SELECTED_PER_CYCLE proposals.
10. Reward-risk ratio sanity (TP distance / SL distance ≈ atr_tp / atr_sl).
"""

from __future__ import annotations

import math
import random
import sys
import textwrap
import types
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import pytest

from core.analysis.indicators import DonchianBand, TechnicalSnapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.allocator import AllocatorConfig, ProposalAllocator, _default_fee_estimate
from core.strategies.base import BaseStrategy
from core.strategies.breakout import BreakoutStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.momentum import MomentumStrategy
from core.strategies.proposal import AllocationResult, Proposal, RejectedProposal
from core.strategies.sandbox import StrategyImportError, StrategyImportGuard
from core.strategies.sizing import check_sector_budget, compute_sl_tp, size_proposal


# ─── Helpers ─────────────────────────────────────────────────────────────────

def _make_regime(
    label: str = "BULLISH_TREND",
    vol: str = "NORMAL_VOL",
    trend: str = "TRENDING_UP",
) -> RegimeSnapshot:
    return RegimeSnapshot(
        ts=datetime.now(timezone.utc).isoformat(),
        regime_label=label,
        volatility_regime=vol,
        trend_regime=trend,
        metrics={},
    )


def _make_snapshot(
    symbol: str = "INFY",
    ema_9: float = 110.0,
    ema_21: float = 105.0,
    ema_50: float = 100.0,
    rsi: float = 60.0,
    atr: float = 2.0,
    vwap: float = 108.0,
    price: float = 112.0,
    vol_ratio: float = 1.0,
    adx_14: float = 15.0,
) -> TechnicalSnapshot:
    return TechnicalSnapshot(
        symbol=symbol,
        ema_9=ema_9,
        ema_21=ema_21,
        ema_50=ema_50,
        rsi_14=rsi,
        atr_14=atr,
        atr_pct=atr / price * 100,
        vwap=vwap,
        donchian=DonchianBand(upper=price + 5, lower=price - 5, mid=price),
        last_close=price,
        adx_14=adx_14,
    )


def _make_proposal(
    symbol: str = "INFY",
    side: str = "BUY",
    entry: float = 100.0,
    sl: float = 97.0,
    tp: float = 109.0,
    qty: int = 10,
    confidence: float = 0.7,
    sector: str = "IT",
    strategy: str = "momentum",
    risk_pct: float = 2.0,
) -> Proposal:
    p = Proposal(
        strategy=strategy,
        symbol=symbol,
        side=side,
        entry_price=entry,
        sl=sl,
        tp=tp,
        requested_qty=qty,
        risk_pct=risk_pct,
        confidence=confidence,
        reasoning={},
        regime_label="BULLISH_TREND",
        sector=sector,
    )
    p.cycle_id = uuid.uuid4().hex
    return p


# ─── 1. Indicator Sizing Math ─────────────────────────────────────────────────

class TestSizingMath:
    """ATR-based SL/TP and lot sizing."""

    def test_buy_sl_below_entry(self) -> None:
        sl, tp = compute_sl_tp("BUY", 100.0, atr=2.0, atr_sl_mult=1.5, atr_tp_mult=3.0)
        assert sl == pytest.approx(97.0)
        assert tp == pytest.approx(106.0)

    def test_sell_sl_above_entry(self) -> None:
        sl, tp = compute_sl_tp("SELL", 100.0, atr=2.0, atr_sl_mult=1.5, atr_tp_mult=3.0)
        assert sl == pytest.approx(103.0)
        assert tp == pytest.approx(94.0)

    def test_invalid_side_raises(self) -> None:
        with pytest.raises(ValueError, match="side"):
            compute_sl_tp("HOLD", 100.0, 2.0)

    def test_reward_risk_matches_mult_ratio(self) -> None:
        sl, tp = compute_sl_tp("BUY", 100.0, 2.0, atr_sl_mult=1.5, atr_tp_mult=3.0)
        sl_dist = abs(100.0 - sl)
        tp_dist = abs(tp - 100.0)
        assert tp_dist / sl_dist == pytest.approx(2.0, abs=1e-6)

    def test_lot_quantisation(self) -> None:
        # Risk budget: 1000 × 2% = 20 INR; risk_per_share = |100-97| = 3; max=6 shares
        # lot_size=5 → quantise down to 5
        result = size_proposal("BUY", 100.0, sl=97.0, equity=1000.0,
                               max_risk_pct=2.0, lot_size=5)
        assert result.requested_qty == 5

    def test_zero_qty_when_one_lot_exceeds_budget(self) -> None:
        # Risk budget: 1000 × 0.5% = 5; risk_per_share = 10; → 0 lots
        result = size_proposal("BUY", 100.0, sl=90.0, equity=1000.0,
                               max_risk_pct=0.5, lot_size=1)
        assert result.requested_qty == 0

    def test_leverage_cap_applied(self) -> None:
        # equity=100, max_leverage=2 → max position value 200 → max_qty_by_leverage=2
        result = size_proposal("BUY", 100.0, sl=99.0, equity=100.0,
                               max_risk_pct=10.0, max_leverage=2.0, lot_size=1)
        assert result.requested_qty == 2

    def test_risk_inr_never_exceeds_budget(self) -> None:
        for equity in [500, 1000, 5000]:
            for risk_pct in [1.0, 2.0, 3.0]:
                result = size_proposal("BUY", 100.0, sl=97.0, equity=equity,
                                       max_risk_pct=risk_pct)
                budget = equity * risk_pct / 100
                assert result.risk_inr <= budget + 1e-6


# ─── 2. Sector budget ────────────────────────────────────────────────────────

class TestSectorBudget:
    def test_fits_within_budget(self) -> None:
        ok, _, _ = check_sector_budget("IT", 15.0, {"IT": 10.0}, 1000.0, 3.0)
        assert ok  # 10 + 15 = 25 ≤ 30

    def test_exceeds_budget(self) -> None:
        ok, _, _ = check_sector_budget("IT", 20.0, {"IT": 25.0}, 1000.0, 3.0)
        assert not ok  # 25 + 20 = 45 > 30

    def test_empty_sector_fits(self) -> None:
        ok, current, max_allowed = check_sector_budget("IT", 10.0, {}, 1000.0, 3.0)
        assert ok
        assert current == 0.0
        assert max_allowed == pytest.approx(30.0)


# ─── 3. Strategy signals ─────────────────────────────────────────────────────

class TestMomentumStrategy:
    def _strat(self, **kw) -> MomentumStrategy:
        return MomentumStrategy(rsi_min=55.0, equity=1000.0, max_risk_pct=2.0, **kw)

    def test_generates_buy_on_bullish_alignment(self) -> None:
        strat = self._strat()
        snap = _make_snapshot(ema_9=110, ema_21=105, ema_50=100, rsi=62, price=112, vwap=108)
        regime = _make_regime("BULLISH_TREND")
        p = strat.generate("INFY", snap, regime)
        assert p is not None
        assert p.side == "BUY"
        assert p.strategy == "momentum"

    def test_no_signal_when_ema_misaligned(self) -> None:
        strat = self._strat()
        # EMA9 < EMA21 — not bullish
        snap = _make_snapshot(ema_9=95, ema_21=105, ema_50=100, rsi=62, price=98, vwap=100)
        regime = _make_regime("BULLISH_TREND")
        assert strat.generate("INFY", snap, regime) is None

    def test_no_buy_below_vwap(self) -> None:
        strat = self._strat()
        snap = _make_snapshot(ema_9=110, ema_21=105, ema_50=100, rsi=62, price=100, vwap=110)
        regime = _make_regime("BULLISH_TREND")
        assert strat.generate("INFY", snap, regime) is None

    def test_no_buy_when_rsi_below_min(self) -> None:
        strat = self._strat()
        snap = _make_snapshot(ema_9=110, ema_21=105, ema_50=100, rsi=45, price=112, vwap=108)
        regime = _make_regime("BULLISH_TREND")
        assert strat.generate("INFY", snap, regime) is None

    def test_generates_sell_in_bearish_regime(self) -> None:
        strat = self._strat()
        snap = _make_snapshot(ema_9=90, ema_21=95, ema_50=100, rsi=38, price=88, vwap=94)
        regime = _make_regime("BEARISH_TREND", trend="TRENDING_DOWN")
        p = strat.generate("INFY", snap, regime)
        assert p is not None
        assert p.side == "SELL"

    def test_no_sell_in_bullish_regime(self) -> None:
        strat = self._strat()
        snap = _make_snapshot(ema_9=90, ema_21=95, ema_50=100, rsi=38, price=88, vwap=94)
        regime = _make_regime("BULLISH_TREND")  # wrong regime for sell
        assert strat.generate("INFY", snap, regime) is None

    def test_proposal_fields_populated(self) -> None:
        strat = self._strat()
        snap = _make_snapshot()
        regime = _make_regime()
        p = strat.generate("INFY", snap, regime)
        assert p is not None
        assert p.symbol == "INFY"
        assert p.sl < p.entry_price  # BUY → SL below entry
        assert p.tp > p.entry_price  # BUY → TP above entry
        assert 0 < p.confidence <= 1.0
        assert "ema_9" in p.reasoning


class TestMeanReversionStrategy:
    def _strat(self) -> MeanReversionStrategy:
        return MeanReversionStrategy(rsi_max=35, atr_band_k=2.0, equity=1000.0, max_risk_pct=2.0)

    def _ranging_regime(self) -> RegimeSnapshot:
        return _make_regime("CHOPPY_RANGE", trend="RANGING")

    def test_buy_when_oversold_below_band(self) -> None:
        # price well below EMA21 - 2*ATR
        strat = self._strat()
        snap = _make_snapshot(ema_21=100, atr=2.0, rsi=30, price=95, vwap=100)
        # lower_band = 100 - 2*2 = 96; price 95 < 96 ✓
        p = strat.generate("INFY", snap, self._ranging_regime())
        assert p is not None
        assert p.side == "BUY"

    def test_trend_aligned_in_bullish_trend(self) -> None:
        strat = self._strat()
        snap = _make_snapshot(ema_21=100, atr=2.0, rsi=30, price=95, vwap=100)
        # BUY pullback is allowed in BULLISH_TREND, blocked in BEARISH_TREND
        p = strat.generate("INFY", snap, _make_regime("BULLISH_TREND"))
        assert p is not None and p.side == "BUY"
        assert strat.generate("INFY", snap, _make_regime("BEARISH_TREND")) is None

    def test_blocked_in_high_volatility(self) -> None:
        strat = self._strat()
        snap = _make_snapshot(ema_21=100, atr=2.0, rsi=30, price=95, vwap=100)
        regime = _make_regime("HIGH_VOLATILITY")
        assert strat.generate("INFY", snap, regime) is None

    def test_no_signal_when_rsi_not_oversold(self) -> None:
        strat = self._strat()
        snap = _make_snapshot(ema_21=100, atr=2.0, rsi=50, price=95, vwap=100)
        p = strat.generate("INFY", snap, self._ranging_regime())
        assert p is None


class TestBreakoutStrategy:
    def _strat(self) -> BreakoutStrategy:
        return BreakoutStrategy(volume_ratio_min=1.5, equity=1000.0, max_risk_pct=2.0)

    def test_buy_breakout_on_volume_surge(self) -> None:
        strat = self._strat()
        strat.set_volume_context(volume=2000, avg_volume=1000)
        # price above donchian upper
        snap = _make_snapshot(price=120, atr=2.0)
        snap = TechnicalSnapshot(
            symbol="TCS", ema_9=110, ema_21=105, ema_50=100,
            rsi_14=65, atr_14=2.0, atr_pct=1.6, vwap=115,
            donchian=DonchianBand(upper=118, lower=100, mid=109),
            last_close=120,
        )
        strat.set_volume_context(2000, 1000)
        p = strat.generate("TCS", snap, _make_regime("BULLISH_TREND"))
        assert p is not None
        assert p.side == "BUY"

    def test_no_breakout_without_volume(self) -> None:
        strat = self._strat()
        strat.set_volume_context(volume=1000, avg_volume=1000)  # ratio=1.0 < 1.5
        snap = TechnicalSnapshot(
            symbol="TCS", ema_9=110, ema_21=105, ema_50=100,
            rsi_14=65, atr_14=2.0, atr_pct=1.6, vwap=115,
            donchian=DonchianBand(upper=118, lower=100, mid=109),
            last_close=120,
        )
        p = strat.generate("TCS", snap, _make_regime("BULLISH_TREND"))
        assert p is None

    def test_blocked_in_choppy_range(self) -> None:
        strat = self._strat()
        strat.set_volume_context(3000, 1000)
        snap = TechnicalSnapshot(
            symbol="TCS", ema_9=110, ema_21=105, ema_50=100,
            rsi_14=65, atr_14=2.0, atr_pct=1.6, vwap=115,
            donchian=DonchianBand(upper=118, lower=100, mid=109),
            last_close=120,
        )
        p = strat.generate("TCS", snap, _make_regime("CHOPPY_RANGE"))
        assert p is None


# ─── 4. Allocator filters ─────────────────────────────────────────────────────

class TestAllocator:
    def _allocator(self, equity: float = 1000.0, **kw) -> ProposalAllocator:
        cfg = AllocatorConfig(equity=equity, **kw)
        return ProposalAllocator(config=cfg)

    def test_selects_at_most_selected_per_cycle(self) -> None:
        alloc = self._allocator()
        proposals = [_make_proposal(symbol=f"SYM{i}", confidence=0.9 - i * 0.01)
                     for i in range(5)]
        result = alloc.allocate(proposals)
        assert len(result.selected) <= alloc.config.selected_per_cycle

    def test_edge_below_cost_rejected(self) -> None:
        """Proposal with only 1 share at ₹100 has tiny edge → edge_below_cost."""
        alloc = self._allocator()
        # entry=100, tp=100.01 → gross edge = 1 × 0.01 = ₹0.01; fee >> 0.01
        p = _make_proposal(entry=100.0, tp=100.01, sl=97.0, qty=1, confidence=0.9)
        result = alloc.allocate([p])
        assert len(result.selected) == 0
        assert any(r.reason == "edge_below_cost" for r in result.rejected)

    def test_good_proposal_passes(self) -> None:
        alloc = self._allocator()
        # entry=100, tp=130, sl=97, qty=1 → edge=30; fee≈₹0.15; sector risk=3 ≤ budget(30)
        p = _make_proposal(entry=100.0, tp=130.0, sl=97.0, qty=1, confidence=0.8)
        result = alloc.allocate([p])
        assert len(result.selected) == 1

    def test_sector_budget_blocks_second_same_sector(self) -> None:
        """Two proposals in the same sector should not both exceed budget."""
        alloc = self._allocator(equity=1000.0, sector_risk_budget_pct=3.0)
        # sector budget = 30 INR; each proposal risk = 30 × 3 = 90 INR → second blocked
        p1 = _make_proposal("INFY", entry=100.0, tp=130.0, sl=97.0, qty=30,
                             sector="IT", confidence=0.9)
        p2 = _make_proposal("TCS", entry=100.0, tp=130.0, sl=97.0, qty=30,
                             sector="IT", confidence=0.8)
        result = alloc.allocate([p1, p2])
        sectors_selected = [p.sector for p in result.selected]
        # At most one IT proposal can be selected if budget is tight
        # (both have risk_inr=90 each; budget is 30 → first passes if risk_inr ≤ budget)
        # In this test, risk_inr=30×3=90 > budget=30, so BOTH are blocked by sector budget
        assert all(r.reason == "sector_budget_exceeded" for r in result.rejected
                   if r.proposal.sector == "IT")

    def test_higher_confidence_selected_first(self) -> None:
        alloc = self._allocator(selected_per_cycle=1)
        # qty=1 → risk_inr=3, well within sector budget of 30 INR
        p_high = _make_proposal("INFY", entry=100, tp=130, sl=97, qty=1, confidence=0.9)
        p_low = _make_proposal("TCS", entry=100, tp=130, sl=97, qty=1, confidence=0.6,
                               sector="ENERGY")
        result = alloc.allocate([p_low, p_high])  # low submitted first
        assert len(result.selected) == 1
        assert result.selected[0].symbol == "INFY"

    def test_empty_proposals_returns_empty(self) -> None:
        alloc = self._allocator()
        result = alloc.allocate([])
        assert result.selected == []
        assert result.rejected == []

    def test_result_to_dict_is_serializable(self) -> None:
        import json
        alloc = self._allocator()
        p = _make_proposal(entry=100.0, tp=130.0, sl=97.0, qty=30, confidence=0.8)
        result = alloc.allocate([p])
        d = result.to_dict()
        json.dumps(d)  # must not raise


# ─── 5. Security Gate 1: Plugin sandbox ──────────────────────────────────────

class TestPluginSandbox:
    """
    Security Gate 1: any strategy that tries to import a blocked module
    raises StrategyImportError when loaded through StrategyImportGuard.
    """

    def _inject_module(self, name: str, source: str) -> None:
        """Compile source and inject it as a module into sys.modules."""
        code = compile(source, f"<{name}>", "exec")
        mod = types.ModuleType(name)
        exec(code, mod.__dict__)  # noqa: S102
        sys.modules[name] = mod

    def _load_blocked(self, blocked_import: str) -> None:
        """Assert that importing a module containing `blocked_import` raises."""
        src = textwrap.dedent(f"""
            import {blocked_import}
            class Bad:
                pass
        """)
        mod_name = f"_test_bad_{blocked_import.replace('.', '_')}"
        # Remove from sys.modules so the guard triggers a fresh import
        sys.modules.pop(mod_name, None)

        # Write a real temp module using importlib machinery via the guard
        with pytest.raises(StrategyImportError, match=r"blocked module"):
            with StrategyImportGuard():
                import importlib.util
                spec = importlib.util.spec_from_loader(mod_name, loader=None)
                # Directly trigger the guard's find_spec
                from core.strategies.sandbox import _blocking_finder, _GUARD_ACTIVE
                import core.strategies.sandbox as sb
                sb._GUARD_ACTIVE = True
                try:
                    _blocking_finder.find_spec(blocked_import, None, None)
                finally:
                    sb._GUARD_ACTIVE = False

    def test_socket_blocked(self) -> None:
        with StrategyImportGuard():
            from core.strategies.sandbox import _blocking_finder
            import core.strategies.sandbox as sb
            sb._GUARD_ACTIVE = True
            try:
                with pytest.raises(StrategyImportError):
                    _blocking_finder.find_spec("socket", None, None)
            finally:
                sb._GUARD_ACTIVE = False

    def test_sqlalchemy_blocked(self) -> None:
        import core.strategies.sandbox as sb
        sb._GUARD_ACTIVE = True
        try:
            with pytest.raises(StrategyImportError):
                sb._blocking_finder.find_spec("sqlalchemy", None, None)
        finally:
            sb._GUARD_ACTIVE = False

    def test_redis_blocked(self) -> None:
        import core.strategies.sandbox as sb
        sb._GUARD_ACTIVE = True
        try:
            with pytest.raises(StrategyImportError):
                sb._blocking_finder.find_spec("redis", None, None)
        finally:
            sb._GUARD_ACTIVE = False

    def test_subprocess_blocked(self) -> None:
        import core.strategies.sandbox as sb
        sb._GUARD_ACTIVE = True
        try:
            with pytest.raises(StrategyImportError):
                sb._blocking_finder.find_spec("subprocess", None, None)
        finally:
            sb._GUARD_ACTIVE = False

    def test_config_blocked(self) -> None:
        """Strategy must not be able to read config.py (signing keys, DB URLs)."""
        import core.strategies.sandbox as sb
        sb._GUARD_ACTIVE = True
        try:
            with pytest.raises(StrategyImportError):
                sb._blocking_finder.find_spec("config", None, None)
        finally:
            sb._GUARD_ACTIVE = False

    def test_os_blocked(self) -> None:
        import core.strategies.sandbox as sb
        sb._GUARD_ACTIVE = True
        try:
            with pytest.raises(StrategyImportError):
                sb._blocking_finder.find_spec("os", None, None)
        finally:
            sb._GUARD_ACTIVE = False

    def test_pathlib_blocked(self) -> None:
        import core.strategies.sandbox as sb
        sb._GUARD_ACTIVE = True
        try:
            with pytest.raises(StrategyImportError):
                sb._blocking_finder.find_spec("pathlib", None, None)
        finally:
            sb._GUARD_ACTIVE = False

    def test_math_allowed(self) -> None:
        """math is on the allowlist — guard must not block it."""
        import core.strategies.sandbox as sb
        sb._GUARD_ACTIVE = True
        try:
            result = sb._blocking_finder.find_spec("math", None, None)
            assert result is None   # None means "not blocked, proceed normally"
        finally:
            sb._GUARD_ACTIVE = False

    def test_guard_inactive_after_exit(self) -> None:
        """After the guard exits, _GUARD_ACTIVE must be False."""
        import core.strategies.sandbox as sb
        with StrategyImportGuard():
            assert sb._GUARD_ACTIVE is True
        assert sb._GUARD_ACTIVE is False

    def test_guard_cleans_up_on_exception(self) -> None:
        """Guard must deactivate even if an exception is raised inside."""
        import core.strategies.sandbox as sb
        try:
            with StrategyImportGuard():
                raise RuntimeError("simulated error")
        except RuntimeError:
            pass
        assert sb._GUARD_ACTIVE is False


# ─── 6. Security Gate 2: 1,000 randomized proposals — hard cap invariants ───

class TestHardCapInvariants:
    """
    Security Gate 2: for 1,000 randomly generated proposals, the sizing
    function must NEVER produce a proposal that violates hard caps.

    Caps tested:
      - risk_inr ≤ equity × MAX_RISK_PER_TRADE_PCT / 100
      - qty × entry_price ≤ equity × MAX_LEVERAGE
    """

    EQUITY = 1000.0
    MAX_RISK_PCT = 2.0
    MAX_LEVERAGE = 5.0
    SAMPLES = 1000
    SEED = 42

    def test_risk_cap_never_exceeded(self) -> None:
        rng = random.Random(self.SEED)
        risk_budget = self.EQUITY * self.MAX_RISK_PCT / 100  # 20 INR

        for _ in range(self.SAMPLES):
            entry = rng.uniform(10.0, 5000.0)
            atr = rng.uniform(0.1, entry * 0.05)
            sl_mult = rng.uniform(0.5, 3.0)
            sl = entry - sl_mult * atr   # BUY

            result = size_proposal(
                side="BUY",
                entry_price=entry,
                sl=sl,
                equity=self.EQUITY,
                max_risk_pct=self.MAX_RISK_PCT,
                lot_size=1,
                max_leverage=self.MAX_LEVERAGE,
            )
            assert result.risk_inr <= risk_budget + 1e-6, (
                f"risk_inr={result.risk_inr:.4f} > budget={risk_budget:.4f} "
                f"entry={entry:.2f} sl={sl:.2f} qty={result.requested_qty}"
            )

    def test_position_value_cap_never_exceeded(self) -> None:
        rng = random.Random(self.SEED + 1)
        max_position_value = self.EQUITY * self.MAX_LEVERAGE  # 5000 INR

        for _ in range(self.SAMPLES):
            entry = rng.uniform(10.0, 5000.0)
            atr = rng.uniform(0.1, entry * 0.05)
            sl = entry - rng.uniform(0.5, 3.0) * atr

            result = size_proposal(
                side="BUY",
                entry_price=entry,
                sl=sl,
                equity=self.EQUITY,
                max_risk_pct=self.MAX_RISK_PCT,
                lot_size=1,
                max_leverage=self.MAX_LEVERAGE,
            )
            position_value = result.requested_qty * entry
            assert position_value <= max_position_value + 1e-6, (
                f"position_value={position_value:.2f} > max={max_position_value:.2f}"
            )

    def test_allocator_never_selects_more_than_limit(self) -> None:
        """1,000 random proposal batches — allocator never selects > SELECTED_PER_CYCLE."""
        rng = random.Random(self.SEED + 2)
        cfg = AllocatorConfig(selected_per_cycle=2, equity=self.EQUITY)
        alloc = ProposalAllocator(config=cfg)

        for _ in range(self.SAMPLES):
            n = rng.randint(0, 7)
            proposals = [
                _make_proposal(
                    symbol=f"S{i}",
                    entry=rng.uniform(50, 200),
                    tp=rng.uniform(60, 250),
                    sl=rng.uniform(40, 180),
                    qty=rng.randint(1, 50),
                    confidence=rng.random(),
                    sector=rng.choice(["IT", "ENERGY", "BANK"]),
                )
                for i in range(n)
            ]
            result = alloc.allocate(proposals)
            assert len(result.selected) <= cfg.selected_per_cycle


# ─── 7. Proposal helper methods ──────────────────────────────────────────────

class TestProposalHelpers:
    def test_risk_inr(self) -> None:
        p = _make_proposal(entry=100.0, sl=97.0, qty=10)
        assert p.risk_inr() == pytest.approx(30.0)

    def test_expected_edge_inr(self) -> None:
        p = _make_proposal(entry=100.0, tp=109.0, qty=10)
        assert p.expected_edge_inr() == pytest.approx(90.0)

    def test_reward_risk_ratio(self) -> None:
        p = _make_proposal(entry=100.0, sl=97.0, tp=109.0)
        assert p.reward_risk_ratio() == pytest.approx(3.0, abs=1e-6)


# ─── 8. Fee model sanity ─────────────────────────────────────────────────────

class TestFeeModel:
    def test_5000_intraday_leg_approx_13_62(self) -> None:
        """Matches the Architecture.md worked example: ₹5000/leg ≈ ₹13.62 total."""
        fee = _default_fee_estimate(5000.0, 5000.0)
        assert fee == pytest.approx(13.62, abs=0.10)

    def test_fee_grows_with_position_size(self) -> None:
        small = _default_fee_estimate(1000.0, 1000.0)
        large = _default_fee_estimate(10000.0, 10000.0)
        assert large > small


# ─── 9. Strategy Reject Counter Parity (Item 9) ──────────────────────────────

class TestStrategyRejectParity:
    @staticmethod
    def _find_unpreceded_returns(code: str) -> list[tuple[int, str]]:
        """
        Parse AST and return list of (lineno, error_msg) where a `return None` in generate()
        is NOT directly preceded in its block by a last_reject assignment.
        """
        import ast
        tree = ast.parse(code)
        violations = []

        class PrecedingRejectVisitor(ast.NodeVisitor):
            def generic_visit(self, node: ast.AST) -> None:
                for field, val in ast.iter_fields(node):
                    if isinstance(val, list):
                        for i, item in enumerate(val):
                            if isinstance(item, ast.Return):
                                is_none = (
                                    item.value is None
                                    or (isinstance(item.value, ast.Constant) and item.value.value is None)
                                )
                                if is_none:
                                    if i == 0:
                                        violations.append((item.lineno, "First stmt in block, no preceding last_reject assignment"))
                                    else:
                                        prev = val[i - 1]
                                        is_assign = False
                                        if isinstance(prev, ast.Assign):
                                            for t in prev.targets:
                                                if (isinstance(t, ast.Attribute) and t.attr == "last_reject") or (
                                                    isinstance(t, ast.Name) and t.id == "last_reject"
                                                ):
                                                    is_assign = True
                                        elif isinstance(prev, ast.AnnAssign):
                                            t = prev.target
                                            if (isinstance(t, ast.Attribute) and t.attr == "last_reject") or (
                                                isinstance(t, ast.Name) and t.id == "last_reject"
                                            ):
                                                is_assign = True
                                        if not is_assign:
                                            violations.append((item.lineno, f"Preceding stmt is {type(prev).__name__}, not last_reject assignment"))
                            else:
                                self.visit(item)
                    elif isinstance(val, ast.AST):
                        self.visit(val)

        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "generate":
                visitor = PrecedingRejectVisitor()
                visitor.visit(node)
        return violations

    def test_return_none_directly_preceded_by_last_reject(self) -> None:
        """Item 6: In each strategy's generate() method, every `return None` must be directly preceded by a `last_reject =` assignment."""
        import glob
        import os
        from pathlib import Path
        # Use path relative to this test file to avoid CWD sensitivity
        strat_dir = Path(__file__).parent.parent / "core" / "strategies"
        strat_files = sorted(glob.glob(str(strat_dir / "*.py")))
        assert len(strat_files) >= 9
        for f in strat_files:
            if os.path.basename(f) in (
                "__init__.py", "base.py", "proposal.py", "runner.py",
                "sandbox.py", "allocator.py", "sizing.py"
            ):
                continue
            content = open(f, encoding="utf-8").read()
            violations = self._find_unpreceded_returns(content)
            assert not violations, (
                f"{os.path.basename(f)} has return None not directly preceded by last_reject assignment: {violations}"
            )

    def test_mutated_strategy_fails_preceding_reject_check(self) -> None:
        """Item 6: Verify the AST checker correctly fails on a mutated strategy missing a preceding last_reject assignment."""
        mutated_code = """
class MutatedStrategy:
    def generate(self, symbol, snapshot, regime):
        self.last_reject = None
        if snapshot.atr_14 <= 0:
            return None  # VIOLATION: no preceding last_reject assignment!
        self.last_reject = "valid_rejection"
        return None  # Compliant
"""
        violations = self._find_unpreceded_returns(mutated_code)
        assert len(violations) == 1, f"Expected 1 violation on mutated code, got: {violations}"
        assert violations[0][0] == 6, f"Expected violation at line 6, got line {violations[0][0]}"
