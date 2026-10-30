"""Unit tests for core.learner.shadow_resolver."""

from core.learner.shadow_resolver import ShadowResolver


def test_shadow_resolver_long_sl_first():
    resolver = ShadowResolver(slippage_pct=0.0005)

    proposal = {
        "id": 101,
        "symbol": "TCS",
        "strategy_name": "orb",
        "predicted_direction": "LONG",
        "entry_price": 100.0,
        "sl": 95.0,
        "tp": 110.0,
        "predicted_confidence": 0.80,
    }

    # First candle open is 100.0 -> entry is 100.0 * 1.0005 = 100.05
    # Second candle has low=94.0 (hits SL 95.0) and high=112.0 (hits TP 110.0)
    # SL-first rule mandates SL exit!
    candles = [
        {"open": 100.0, "high": 101.0, "low": 99.5, "close": 100.5},
        {"open": 100.5, "high": 112.0, "low": 94.0, "close": 108.0},
    ]

    results = resolver.resolve([proposal], {"TCS": candles})
    assert len(results) == 1
    res = results[0]
    assert res.prediction_id == 101
    assert res.exit_reason == "SL"
    assert res.is_win is False
    assert res.realized_r < 0
    # Overconfident on a loss (conf=0.8, outcome=0 -> (0.8)^2 = 0.64 > 0.35) -> is_fault True
    assert res.is_fault is True


def test_shadow_resolver_long_tp_hit():
    resolver = ShadowResolver(slippage_pct=0.0005)

    proposal = {
        "id": 102,
        "symbol": "INFY",
        "strategy_name": "breakout",
        "predicted_direction": "LONG",
        "entry_price": 100.0,
        "sl": 95.0,
        "tp": 110.0,
        "predicted_confidence": 0.60,
    }

    # Candle 1: Open 100.0 (entry 100.05)
    # Candle 2: High 111.0 (hits TP 110.0), Low 98.0 (does not hit SL 95.0)
    candles = [
        {"open": 100.0, "high": 101.0, "low": 99.5, "close": 100.2},
        {"open": 100.2, "high": 111.0, "low": 98.0, "close": 110.5},
    ]

    results = resolver.resolve([proposal], {"INFY": candles})
    assert len(results) == 1
    res = results[0]
    assert res.exit_reason == "TP"
    assert res.is_win is True
    assert res.realized_r > 0
    # Brier (0.6 - 1.0)^2 = 0.16 <= 0.35 -> is_fault False
    assert res.is_fault is False


def test_shadow_resolver_short_sl_and_slippage():
    resolver = ShadowResolver(slippage_pct=0.001)  # 0.1% slippage

    proposal = {
        "id": 103,
        "symbol": "BTCUSDT",
        "strategy_name": "mean_reversion",
        "predicted_direction": "SHORT",
        "entry_price": 50000.0,
        "sl": 51000.0,
        "tp": 48000.0,
        "predicted_confidence": 0.55,
    }

    # For SHORT, entry with slippage is 50000 * (1 - 0.001) = 49950
    # Candle 2: High 51500 (hits SL 51000), Low 49000
    candles = [
        {"open": 50000.0, "high": 50100.0, "low": 49800.0, "close": 49900.0},
        {"open": 49900.0, "high": 51500.0, "low": 49000.0, "close": 50800.0},
    ]

    results = resolver.resolve([proposal], {"BTCUSDT": candles})
    assert len(results) == 1
    res = results[0]
    assert res.exit_reason == "SL"
    assert res.is_win is False
    assert res.realized_r < 0

