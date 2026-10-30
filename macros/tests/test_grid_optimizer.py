"""Unit tests for GridOptimizer in core.learner.optimizer."""

from core.learner.optimizer import GridOptimizer


def test_grid_optimizer_insufficient_trades():
    opt = GridOptimizer()
    trades = [{"realized_r": 0.5}] * 5
    assert opt.select_best_pair(trades, 2.0, 2.0) is None


def test_grid_optimizer_finds_improvement():
    opt = GridOptimizer(pairs=[(1.5, 2.0), (2.0, 2.0), (2.5, 3.0)])

    # Construct 10 simulated trades where ATR is 1.0, Entry is 100.
    # Current pair is (2.0, 2.0) -> SL is 98.0, TP is 104.0
    # Candidate pair (1.5, 2.0) -> SL is 98.5, TP is 103.0
    # Candle low is 99.0, candle high is 103.5.
    # Under current (2.0, 2.0), high (103.5) < TP (104.0) -> didn't reach TP (returns 0.2R)
    # Under candidate (1.5, 2.0), high (103.5) >= TP (103.0) -> hits TP! (+2.0R)
    trades = [
        {
            "entry": 100.0,
            "atr": 1.0,
            "side": "LONG",
            "realized_r": 0.2,
            "candle_low": 99.0,
            "candle_high": 103.5,
        }
        for _ in range(12)
    ]

    proposal = opt.select_best_pair(trades, current_atr_sl_mult=2.0, current_rr_ratio=2.0)
    assert proposal is not None
    assert proposal.is_improvement is True
    assert proposal.atr_sl_mult == 1.5
    assert proposal.rr_ratio == 2.0


def test_grid_optimizer_current_already_optimal():
    opt = GridOptimizer(pairs=[(2.0, 2.0)])
    trades = [{"realized_r": 1.5, "entry": 100.0, "atr": 1.0, "side": "LONG"}] * 15
    proposal = opt.select_best_pair(trades, current_atr_sl_mult=2.0, current_rr_ratio=2.0)
    assert proposal is None

