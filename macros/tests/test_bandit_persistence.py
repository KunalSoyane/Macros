"""Unit tests for StrategyBandit Empirical-Bayes pooling and state persistence."""

from unittest.mock import MagicMock
from core.learner.bandit import StrategyBandit, get_vol_bucket


def test_vol_bucket_thresholds():
    assert get_vol_bucket(0.005) == "LOW"
    assert get_vol_bucket(0.015) == "MED"
    assert get_vol_bucket(0.030) == "HIGH"


def test_empirical_bayes_pooling():
    bandit = StrategyBandit()

    # Update two arms with known win/losses
    bandit.update_pooled("orb", "BULLISH_TREND", "MED", won=True, pnl=1.5)
    bandit.update_pooled("orb", "BULLISH_TREND", "MED", won=True, pnl=2.0)
    bandit.update_pooled("mean_reversion", "CHOPPY_RANGE", "LOW", won=False, pnl=-1.0)

    # Check that pooled arm is tracked
    key1 = ("orb", "BULLISH_TREND", "MED")
    assert key1 in bandit.pooled_arms
    assert bandit.pooled_arms[key1].total_wins == 2

    # A brand new arm should be seeded from the population hyper-prior
    # rather than default flat 1.0, 1.0
    key2 = ("gap_and_go", "BULLISH_TREND", "HIGH")
    bandit.update_pooled("gap_and_go", "BULLISH_TREND", "HIGH", won=True)
    assert key2 in bandit.pooled_arms


def test_bandit_persistence_and_hydration():
    bandit = StrategyBandit()
    bandit.update("orb", won=True, pnl=5.0)
    bandit.update_pooled("orb", "BULLISH_TREND", "MED", won=True, pnl=5.0)

    # Mock DB session and LearnerParameter row
    mock_session = MagicMock()
    mock_row = None

    def mock_execute(stmt):
        mock_result = MagicMock()
        mock_result.scalar_one_or_none.return_value = mock_row
        return mock_result

    mock_session.execute.side_effect = mock_execute

    # When persist_state is called, it adds a new row if None
    def mock_add(obj):
        nonlocal mock_row
        mock_row = obj

    mock_session.add.side_effect = mock_add

    bandit.persist_state(mock_session)
    assert mock_row is not None
    assert mock_row.extra_data is not None

    # Now load state from that session
    hydrated = StrategyBandit.load_state(mock_session)
    # update_pooled("orb",...) also calls update("orb",...) internally,
    # so after update("orb") + update_pooled("orb") the global arm has 2 wins.
    assert hydrated.arms["orb"].total_wins == 2
    key = ("orb", "BULLISH_TREND", "MED")
    assert key in hydrated.pooled_arms
    assert hydrated.pooled_arms[key].total_wins == 1

