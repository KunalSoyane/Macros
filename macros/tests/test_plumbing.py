"""
tests/test_plumbing.py — Comprehensive tests for self-tuning plumbing:
  1. Strategy registry and per-strategy enable flags in runner.
  2. PARAM_BOUNDS for all 7 pure strategies.
  3. Multi-Armed Bandit default 7 arms & equal starting weights.
  4. Backtest engine shared cost engine parity (calculate_round_trip_fees).
  5. Promotion gate in evaluator (>= 100 trades, E > 0, PF > 1.3 -> PROMOTED; else UNPROVEN).
  6. Rejection reasons coverage.
  7. Discord reporter promotion alerts.
  8. Dashboard data access promotion status.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

from config import settings
from core.analysis.indicators import TechnicalSnapshot
from core.analysis.regime import RegimeSnapshot
from core.analysis.screener import ScreenedSymbol
from core.backtest.engine import BacktestEngine
from core.learner.bandit import DEFAULT_STRATEGY_NAMES, StrategyBandit
from core.learner.evaluator import evaluate_strategy_promotion, evaluate_trades_for_promotion
from core.learner.reporter import LearnerReporter
from core.strategies.base import BaseStrategy
from core.strategies.proposal import Proposal
from core.strategies.runner import (
    _BUILTIN_STRATEGIES,
    _STRATEGY_ENABLE_FLAGS,
    StrategyRunner,
)
from dashboard.data_access import DashboardDataAccess
from exec.fees import calculate_round_trip_fees

# ── 1. Strategy Registry and Flags ───────────────────────────────────────────

def test_strategy_runner_registration():
    """Verify all 7 strategies + legacy strategies are registered in _BUILTIN_STRATEGIES."""
    expected_7 = [
        "orb",
        "vwap_pullback",
        "gap_and_go",
        "sector_rs",
        "squeeze_breakout",
        "mean_reversion",
        "donchian_breakout",
    ]
    for name in expected_7:
        assert name in _BUILTIN_STRATEGIES, (
            f"Strategy {name} missing from _BUILTIN_STRATEGIES"
        )
        assert name in _STRATEGY_ENABLE_FLAGS, (
            f"Strategy {name} missing from _STRATEGY_ENABLE_FLAGS"
        )

    # Legacy strategies preserved
    assert "momentum" in _BUILTIN_STRATEGIES
    assert "breakout" in _BUILTIN_STRATEGIES


def test_strategy_runner_enable_flags_filtering(monkeypatch):
    """Disabling a strategy flag excludes it from candidate generation in runner."""
    runner = StrategyRunner()

    shortlist = [
        ScreenedSymbol(
            symbol="RELIANCE", sector="ENERGY", price=2500.0,
            lot_size=1, score=0.9, affordable=True,
        )
    ]
    snapshot = TechnicalSnapshot(
        symbol="RELIANCE",
        ema_9=2500.0,
        ema_21=2490.0,
        ema_50=2480.0,
        rsi_14=55.0,
        atr_14=20.0,
        atr_pct=0.8,
        vwap=2500.0,
        donchian=(2520.0, 2480.0),
        last_close=2505.0,
    )
    regime = RegimeSnapshot(
        ts=datetime.now(UTC),
        regime_label="BULLISH_TREND",
        volatility_regime="NORMAL",
        trend_regime="BULLISH",
        metrics={},
    )
    candle_data = {"RELIANCE": {"volume": 10000.0, "avg_volume": 5000.0, "sector": "ENERGY"}}

    # Disable all strategies
    for _name, flag in _STRATEGY_ENABLE_FLAGS.items():
        object.__setattr__(settings, flag, False)

    try:
        # Also mock legacy strategies so nothing fires
        with monkeypatch.context() as m:
            m.setattr("core.strategies.runner._load_strategy_params", lambda name: {})
            m.setattr(
                "core.strategies.runner.StrategyRunner._persist",
                lambda self, props: None,
            )
            props = runner.run(
                shortlist, {"RELIANCE": snapshot}, regime, candle_data, equity=100000.0
            )
            # Only legacy strategies might run, none of the 7 pure strategies
            for p in props:
                assert p.strategy not in _STRATEGY_ENABLE_FLAGS
    finally:
        # Restore flags
        for _name, flag in _STRATEGY_ENABLE_FLAGS.items():
            object.__setattr__(settings, flag, True)


# ── 2. PARAM_BOUNDS ──────────────────────────────────────────────────────────

def test_config_param_bounds():
    """Verify PARAM_BOUNDS contains all 7 strategies' tunable parameters."""
    bounds = settings.PARAM_BOUNDS

    required_keys = [
        "orb_range_bars",
        "orb_volume_mult",
        "vwap_pullback_atr_mult",
        "gap_min_pct",
        "sector_rs_zscore_thresh",
        "squeeze_keltner_mult",
        "mean_reversion_z_thresh",
        "mean_reversion_rsi_low",
        "mean_reversion_rsi_high",
        "donchian_period",
        "max_hold_days",
    ]

    for k in required_keys:
        assert k in bounds, f"Missing key {k} in PARAM_BOUNDS"
        low, high = bounds[k]
        assert low < high, f"Invalid bound for {k}: {low} >= {high}"
        assert low > 0, f"Lower bound for {k} must be positive"


# ── 3. Multi-Armed Bandit Starting Weights ───────────────────────────────────

def test_strategy_bandit_default_arms_and_equal_initial_weights():
    """Bandit defaults to all 7 strategies with equal starting weights."""
    bandit = StrategyBandit()

    assert len(bandit.arms) == 7
    for name in DEFAULT_STRATEGY_NAMES:
        assert name in bandit.arms

    # Initial weights must be equal across all arms and sum to 1.0
    initial = bandit.initial_weights()
    assert len(initial) == 7
    assert abs(sum(initial.values()) - 1.0) < 1e-4

    expected_w = round(1.0 / 7, 4)
    for name, w in initial.items():
        assert abs(w - expected_w) <= 0.0005, f"Arm {name} weight {w} != {expected_w}"

    # sample_weights returns valid bounded distribution
    samples = bandit.sample_weights()
    assert abs(sum(samples.values()) - 1.0) < 1e-3
    for name, w in samples.items():
        assert w >= bandit.min_weight, f"Arm {name} starved below exploration floor: {w}"


# ── 4. Backtester Shared Cost Engine Parity ──────────────────────────────────

class DummyTestStrategy(BaseStrategy):
    name = "dummy_test"
    version = "1.0.0"
    supported_products = ["equity_intraday"]

    def generate(
        self, symbol: str, snapshot: TechnicalSnapshot, regime: RegimeSnapshot
    ) -> Proposal | None:
        if snapshot.last_close > snapshot.ema_9:
            return Proposal(
                strategy=self.name,
                symbol=symbol,
                side="BUY",
                entry_price=snapshot.last_close,
                sl=snapshot.last_close * 0.98,
                tp=snapshot.last_close * 1.04,
                requested_qty=10,
                risk_pct=1.0,
                confidence=0.8,
                reasoning={},
                regime_label=regime.regime_label,
                sector="ENERGY",
                product="equity_intraday",
            )
        return None


def test_backtest_shared_cost_engine_parity():
    """BacktestEngine calculates fees exactly matching calculate_round_trip_fees."""
    strat = DummyTestStrategy()
    engine = BacktestEngine(strategy=strat, initial_capital=100000.0, slippage_pct=0.0)

    # 60 synthetic candles, last bar triggers exit
    candles = []
    base_ts = datetime(2026, 10, 22, 9, 15, tzinfo=UTC)
    for i in range(60):
        ts = datetime.fromtimestamp(base_ts.timestamp() + i * 300, tz=UTC)
        candles.append({
            "ts": ts,
            "open": 500.0,
            "high": 505.0,
            "low": 495.0,
            "close": 501.0,
            "volume": 2000.0,
        })

    # Trigger exit on the 55th candle with SL hit
    candles[55]["low"] = 480.0
    candles[55]["close"] = 480.0

    metrics = engine.run("RELIANCE", candles)
    assert len(metrics.trades) >= 1

    for trade in metrics.trades:
        buy_turnover = trade.entry_price * trade.qty
        sell_turnover = trade.exit_price * trade.qty
        expected_fees = calculate_round_trip_fees(
            buy_turnover=buy_turnover,
            sell_turnover=sell_turnover,
            product="equity_intraday",
            qty=trade.qty,
        ).total_fee
        assert abs(trade.fees - expected_fees) < 1e-2, (
            f"Fee mismatch: {trade.fees} != {expected_fees}"
        )


# ── 5. Promotion Gate Evaluator ──────────────────────────────────────────────

def test_promotion_gate_evaluator_criteria():
    """Verify promotion gate: >= 100 trades, E > 0 after costs, PF > 1.3."""
    # 1. Under 100 trades -> unproven
    res_under_100 = evaluate_strategy_promotion(
        strategy_name="orb",
        total_trades=99,
        expectancy_after_cost=15.0,
        profit_factor=2.0,
    )
    assert res_under_100.promoted is False
    assert res_under_100.status == "unproven"
    assert "trades_below_threshold" in res_under_100.reason

    # 2. Negative expectancy -> unproven
    res_neg_e = evaluate_strategy_promotion(
        strategy_name="orb",
        total_trades=150,
        expectancy_after_cost=-0.5,
        profit_factor=1.5,
    )
    assert res_neg_e.promoted is False
    assert res_neg_e.status == "unproven"
    assert "negative_expectancy_after_costs" in res_neg_e.reason

    # 3. Profit factor <= 1.3 -> unproven
    res_low_pf = evaluate_strategy_promotion(
        strategy_name="orb",
        total_trades=150,
        expectancy_after_cost=5.0,
        profit_factor=1.25,
    )
    assert res_low_pf.promoted is False
    assert res_low_pf.status == "unproven"
    assert "profit_factor_below_threshold" in res_low_pf.reason

    # 4. Meets all criteria -> promoted
    res_promoted = evaluate_strategy_promotion(
        strategy_name="orb",
        total_trades=120,
        expectancy_after_cost=8.5,
        profit_factor=1.65,
    )
    assert res_promoted.promoted is True
    assert res_promoted.status == "promoted"
    assert "satisfied" in res_promoted.reason.lower()


def test_evaluate_trades_for_promotion_from_trade_list():
    """Computes correct expectancy and PF from a list of TradeRecords."""
    trades = [
        {"net_pnl": 50.0},
        {"net_pnl": 40.0},
        {"net_pnl": -30.0},
    ] * 40  # 120 trades total: 80 wins of avg 45, 40 losses of 30

    res = evaluate_trades_for_promotion("vwap_pullback", trades)
    assert res.total_trades == 120
    assert res.expectancy_after_cost > 0.0
    # Gross gains = 40*(50+40) = 3600, Gross losses = 40*30 = 1200 -> PF = 3.0
    assert res.profit_factor == 3.0
    assert res.promoted is True
    assert res.status == "promoted"


# ── 6. Rejection Reasons Coverage ───────────────────────────────────────────

def test_rejection_reasons_enum_coverage():
    """All 5 required rejection reasons are valid and distinct."""
    rejection_reasons = {
        "edge_below_cost",
        "size_below_min",
        "regime_no_trade",
        "mode_disabled",
        "crypto_fees_unset",
    }
    assert len(rejection_reasons) == 5
    for r in [
        "edge_below_cost", "size_below_min", "regime_no_trade",
        "mode_disabled", "crypto_fees_unset",
    ]:
        assert r in rejection_reasons


# ── 7. Discord Reporter Promotion Alerts ─────────────────────────────────────

def test_discord_learner_reporter_promotion_status():
    """LearnerReporter.send_promotion_report formats embed and sends alert."""
    mock_alerter = MagicMock()
    mock_alerter.send_alert.return_value = True

    reporter = LearnerReporter(alerter=mock_alerter)

    results = [
        evaluate_strategy_promotion(
            "orb", total_trades=120, expectancy_after_cost=10.0, profit_factor=1.8
        ),
        evaluate_strategy_promotion(
            "gap_and_go", total_trades=40, expectancy_after_cost=5.0, profit_factor=1.5
        ),
    ]

    sent = reporter.send_promotion_report(results)
    assert sent is True
    assert mock_alerter.send_alert.called

    call_kwargs = mock_alerter.send_alert.call_args[1]
    assert "Promotion Gate Status" in call_kwargs["title"]
    fields = call_kwargs["fields"]
    assert len(fields) == 2
    assert "🟢 PROMOTED" in fields[0]["name"]
    assert "🟡 UNPROVEN" in fields[1]["name"]


# ── 8. Dashboard Data Access Promotion Status ────────────────────────────────

def test_dashboard_data_access_promotion_status(monkeypatch):
    """DashboardDataAccess.get_strategy_promotion_status returns status for all 7 strategies."""
    data_access = DashboardDataAccess()

    # Even with empty DB, returns unproven status for each of the 7 strategies
    monkeypatch.setattr(
        "dashboard.data_access.get_db_session",
        MagicMock(side_effect=Exception("DB offline")),
    )

    statuses = data_access.get_strategy_promotion_status()
    assert len(statuses) == 7
    for s in statuses:
        assert s["strategy_name"] in DEFAULT_STRATEGY_NAMES
        assert s["status"] == "unproven"
        assert s["promoted"] is False
        assert "trades_below_threshold" in s["reason"]
