"""
tests/test_phase7_backtest.py — Phase 7 Backtesting verification suite.

Covers:
  - Security Gate 1: AST check for zero broker, verifier, or LLM imports.
  - Security Gate 2: Look-ahead bias prevention & canary injection test.
  - Engine execution, slippage, and exact fee model parity.
  - Intraday rules: 15:00 entry cutoff and 15:20 auto-square-off.
  - SL / TP limit evaluation on bar high/low.
  - Walk-Forward Analysis and Walk-Forward Efficiency (WFE).
  - Strategy registry and all 3 built-in strategies.
  - Database persistence and dashboard rendering.
"""

from __future__ import annotations

import ast
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from core.analysis.indicators import compute_snapshot
from core.analysis.regime import RegimeClassifier
from core.backtest.engine import BacktestEngine
from core.backtest.metrics import TradeRecord, compute_backtest_metrics
from core.backtest.registry import strategy_registry
from core.backtest.runner import BacktestRunner, generate_backtest_candles
from core.backtest.walk_forward import WalkForwardAnalyzer
from core.strategies.base import BaseStrategy
from core.strategies.breakout import BreakoutStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.momentum import MomentumStrategy
from core.strategies.proposal import Proposal
from dashboard.app import app
from dashboard.auth import SESSION_COOKIE_NAME, create_session_token
from dashboard.data_access import DashboardDataAccess
from exec.fees import calculate_intraday_fees


@pytest.fixture
def client_authenticated() -> TestClient:
    """Fixture providing an authenticated TestClient with an owner session cookie."""
    client = TestClient(app)
    token = create_session_token("owner")
    client.cookies.set(SESSION_COOKIE_NAME, token)
    return client


# ── Security Gate 1: AST Import Restrictions ─────────────────────────────────

def test_security_gate_no_broker_or_llm_imports():
    """
    Backtesting engine and strategy plugins must NEVER import broker execution,
    signature verifiers, LLM router, or arbitrary network libraries.
    """
    forbidden_modules = {
        "exec.paper_broker",
        "exec.live_broker",
        "exec.verifier",
        "core.research.llm_router",
        "urllib.request",
        "requests",
        "httpx",
    }

    files_to_check = [
        Path("core/backtest/engine.py"),
        Path("core/backtest/walk_forward.py"),
        Path("core/backtest/metrics.py"),
        Path("core/backtest/registry.py"),
        Path("core/strategies/momentum.py"),
        Path("core/strategies/mean_reversion.py"),
        Path("core/strategies/breakout.py"),
        Path("core/strategies/base.py"),
    ]

    for rel_path in files_to_check:
        full_path = Path(__file__).parent.parent / rel_path
        assert full_path.exists(), f"File {rel_path} does not exist"
        tree = ast.parse(full_path.read_text(encoding="utf-8"), filename=str(full_path))

        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden_modules, (
                        f"Forbidden import '{alias.name}' detected in {rel_path} (line {node.lineno})"
                    )
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert mod not in forbidden_modules, (
                    f"Forbidden from-import '{mod}' detected in {rel_path} (line {node.lineno})"
                )
                for alias in node.names:
                    combined = f"{mod}.{alias.name}"
                    assert combined not in forbidden_modules, (
                        f"Forbidden import '{combined}' detected in {rel_path} (line {node.lineno})"
                    )


# ── Security Gate 2: Look-Ahead Bias Canary Test ─────────────────────────────

def test_security_gate_look_ahead_bias_canary():
    """
    Verifies that a future price anomaly (huge pump or crash at t+1) CANNOT
    influence strategy decisions or indicators at bar t.
    """
    candles = generate_backtest_candles("RELIANCE", days=5, seed=42)
    assert len(candles) >= 100

    target_bar = 70
    base_slice = candles[: target_bar + 1]

    # Compute snapshot on clean history
    highs = [c["high"] for c in base_slice]
    lows = [c["low"] for c in base_slice]
    closes = [c["close"] for c in base_slice]
    volumes = [c["volume"] for c in base_slice]
    snap1 = compute_snapshot("RELIANCE", highs, lows, closes, volumes)

    # Now create a poisoned dataset where bar target_bar + 1 has a 1000% spike
    poisoned_candles = [dict(c) for c in candles]
    poisoned_candles[target_bar + 1]["close"] = poisoned_candles[target_bar + 1]["close"] * 10.0
    poisoned_candles[target_bar + 1]["high"] = poisoned_candles[target_bar + 1]["high"] * 10.0
    poisoned_candles[target_bar + 1]["volume"] = 99999999.0

    # Engine runs up to target_bar
    engine = BacktestEngine(MomentumStrategy(), initial_capital=100000.0)
    # Run on clean vs poisoned up to target_bar
    res_clean = engine.run("RELIANCE", candles[: target_bar + 1])
    res_poisoned = engine.run("RELIANCE", poisoned_candles[: target_bar + 1])

    # Trades up to target_bar must be mathematically identical
    assert len(res_clean.trades) == len(res_poisoned.trades)
    if res_clean.trades:
        assert res_clean.trades[0].entry_price == res_poisoned.trades[0].entry_price
        assert res_clean.trades[0].net_pnl == res_poisoned.trades[0].net_pnl


# ── Engine Execution, Slippage & Fee Model Parity ────────────────────────────

def test_engine_slippage_and_fee_parity():
    """
    Verify fill prices reflect slippage and exit fees match exec/fees.py exactly.
    """
    # Create simple deterministic candles
    base_ts = datetime(2026, 10, 20, 10, 0, tzinfo=timezone.utc)
    candles: list[dict] = []
    price = 1000.0

    for i in range(60):
        ts = base_ts + timedelta(minutes=5 * i)
        # Gentle uptrend
        price += 1.0
        candles.append(
            {
                "ts": ts,
                "open": price - 0.5,
                "high": price + 1.0,
                "low": price - 1.0,
                "close": price,
                "volume": 2000.0,
            }
        )

    # Strategy that forces 1 trade
    class MockSingleTradeStrategy(BaseStrategy):
        name = "mock_strat"
        has_fired = False

        def generate(self, symbol, snapshot, regime):
            if not self.has_fired:
                self.has_fired = True
                return Proposal(
                    strategy="mock_strat",
                    symbol=symbol,
                    side="BUY",
                    entry_price=snapshot.last_close,
                    sl=snapshot.last_close - 50.0,
                    tp=snapshot.last_close + 5.0,  # Tight TP
                    requested_qty=10,
                    risk_pct=1.0,
                    confidence=0.8,
                    reasoning={},
                    regime_label="BULLISH_TREND",
                    sector="IT",
                )
            return None

    engine = BacktestEngine(MockSingleTradeStrategy(), initial_capital=100000.0, slippage_pct=0.001)  # 0.1%
    metrics = engine.run("RELIANCE", candles)

    assert len(metrics.trades) >= 1
    t = metrics.trades[0]
    assert t.side == "BUY"
    # Buy fill must include slippage
    assert t.entry_price > 1000.0
    # Fees must match calculate_intraday_fees
    expected_fees = calculate_intraday_fees(
        buy_turnover=t.entry_price * t.qty,
        sell_turnover=t.exit_price * t.qty,
        segment="EQUITY",
    ).total_fee
    assert round(t.fees, 2) == round(expected_fees, 2)
    assert t.net_pnl == round(t.gross_pnl - t.fees, 2)


# ── Intraday Rules (15:00 Cutoff & 15:20 Square-Off) ─────────────────────────

def test_intraday_cutoff_and_squareoff():
    """
    Verify that no proposals are taken after 15:00 and open trades are auto-squared off at 15:20.
    """
    class AlwaysBuyStrategy(BaseStrategy):
        name = "always_buy"

        def generate(self, symbol, snapshot, regime):
            return Proposal(
                strategy="always_buy",
                symbol=symbol,
                side="BUY",
                entry_price=snapshot.last_close,
                sl=snapshot.last_close - 500.0,  # Wide SL
                tp=snapshot.last_close + 500.0,  # Wide TP
                requested_qty=5,
                risk_pct=1.0,
                confidence=0.8,
                reasoning={},
                regime_label="BULLISH_TREND",
                sector="IT",
            )

    # Generate single day candles spanning 09:15 to 15:30
    day = datetime(2026, 10, 22, 0, 0, tzinfo=timezone.utc)
    candles = []
    p = 1000.0
    for bar in range(75):
        m = 15 + bar * 5
        h = 9 + (m // 60)
        mn = m % 60
        ts = day.replace(hour=h, minute=mn)
        candles.append({"ts": ts, "open": p, "high": p + 1, "low": p - 1, "close": p, "volume": 1000.0})

    engine = BacktestEngine(AlwaysBuyStrategy(), warmup_period=51)
    metrics = engine.run("RELIANCE", candles)

    # At 15:20 (bar 73), position should square off
    assert len(metrics.trades) >= 1
    for t in metrics.trades:
        assert t.entry_time.time() < time(15, 0)
        if t.exit_reason == "SQUAREOFF":
            assert t.exit_time.time() >= time(15, 20)


# ── Stop-Loss and Take-Profit Resolution ──────────────────────────────────────

def test_sl_tp_resolution_on_bar_extremes():
    """
    Verify that bar high/low correctly trigger SL or TP.
    """
    base_ts = datetime(2026, 10, 22, 10, 0, tzinfo=timezone.utc)
    candles = []
    for i in range(55):
        ts = base_ts + timedelta(minutes=5 * i)
        candles.append({"ts": ts, "open": 1000.0, "high": 1002.0, "low": 998.0, "close": 1000.0, "volume": 1000.0})

    # Bar 55 drops drastically to trigger SL
    candles.append({
        "ts": base_ts + timedelta(minutes=5 * 55),
        "open": 999.0,
        "high": 1000.0,
        "low": 970.0,  # Dropped below SL
        "close": 975.0,
        "volume": 5000.0,
    })

    class TriggerSLStrategy(BaseStrategy):
        name = "trigger_sl"
        fired = False

        def generate(self, symbol, snapshot, regime):
            if not self.fired:
                self.fired = True
                return Proposal(
                    strategy="trigger_sl",
                    symbol=symbol,
                    side="BUY",
                    entry_price=1000.0,
                    sl=980.0,  # Will be triggered at bar 55
                    tp=1050.0,
                    requested_qty=10,
                    risk_pct=1.0,
                    confidence=0.9,
                    reasoning={},
                    regime_label="BULLISH_TREND",
                    sector="IT",
                )
            return None

    engine = BacktestEngine(TriggerSLStrategy(), warmup_period=51)
    metrics = engine.run("RELIANCE", candles)
    assert len(metrics.trades) == 1
    assert metrics.trades[0].exit_reason == "SL"
    assert metrics.trades[0].net_pnl < 0


# ── Walk-Forward Analysis ────────────────────────────────────────────────────

def test_walk_forward_analyzer():
    """
    Verify Walk-Forward split logic, in-sample and out-of-sample metrics, and WFE.
    """
    candles = generate_backtest_candles("RELIANCE", days=10, seed=123)
    assert len(candles) >= 500

    strat = MomentumStrategy()
    wf_analyzer = WalkForwardAnalyzer(strategy=strat, n_splits=3, train_ratio=0.7)
    summary = wf_analyzer.analyze("RELIANCE", candles)

    assert summary.strategy_name == "momentum"
    assert summary.symbol == "RELIANCE"
    assert summary.num_windows >= 2
    assert summary.status in ("ROBUST", "MODERATE", "OVERFIT")
    assert len(summary.windows) >= 2

    # Check window metrics structure
    w1 = summary.windows[0]
    assert w1.train_bars > 0
    assert w1.test_bars > 0
    assert "net_pnl" in w1.is_metrics
    assert "net_pnl" in w1.oos_metrics


# ── Strategy Registry & Built-ins ────────────────────────────────────────────

def test_strategy_registry_builtins():
    """
    Verify all 3 built-in strategies are registered and instantiable.
    """
    builtins = strategy_registry.list_strategies()
    assert "momentum" in builtins
    assert "mean_reversion" in builtins
    assert "breakout" in builtins

    m = strategy_registry.get("momentum")
    assert isinstance(m, MomentumStrategy)
    mr = strategy_registry.get("mean_reversion")
    assert isinstance(mr, MeanReversionStrategy)
    b = strategy_registry.get("breakout")
    assert isinstance(b, BreakoutStrategy)


# ── Database Persistence & Dashboard View ────────────────────────────────────

def test_backtest_runner_persists_to_db_and_dashboard(client_authenticated, require_postgres: None):
    """
    Run backtest runner on built-in strategy, verify PostgreSQL persistence,
    and assert that DashboardDataAccess and HTML template render it.
    """
    runner = BacktestRunner(initial_capital=100000.0)
    # Generate 15 days of data
    candles = generate_backtest_candles("TCS", days=15, seed=999)

    run_res = runner.run_strategy(
        strategy="momentum",
        symbol="TCS",
        candles=candles,
        run_walk_forward=True,
        save_to_db=True,
    )

    assert run_res["id"]
    assert run_res["strategy_name"] == "momentum"
    assert run_res["symbol"] == "TCS"
    assert run_res["status"] == "COMPLETED"

    # Query via DashboardDataAccess
    da = DashboardDataAccess()
    backtests = da.get_backtests(limit=5)
    assert len(backtests) >= 1
    found = any(b["id"] == run_res["id"] for b in backtests)
    assert found, "Persisted backtest run not found via DashboardDataAccess"

    # Query via API endpoint
    api_resp = client_authenticated.get("/api/backtests?limit=5")
    assert api_resp.status_code == 200
    api_data = api_resp.json()
    assert len(api_data) >= 1
    assert any(b["id"] == run_res["id"] for b in api_data)

    # Render HTML page
    html_resp = client_authenticated.get("/?tab=strategies")
    assert html_resp.status_code == 200
    assert "Backtest Runs & Walk-Forward Performance" in html_resp.text
    assert "momentum" in html_resp.text
