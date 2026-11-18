"""
tests/test_account_exposure.py — P2: Account-wide exposure enforcement.

Verifies:
  1. sum(notional_i / leverage_i) <= equity  (margin constraint)
  2. sum(notional_i) <= MAX_LEVERAGE * equity  (gross leverage constraint)
  3. When SOL is open (54 @ 182.39, 1x) and LT SELL 14 @ 3509.69 (5x) arrives,
     the new order is rejected because free cash ~131 < required margin 9,827.
"""

from __future__ import annotations

import pytest

from risk_guard.caps import CapBreachError, RiskCapsValidator

# ---------------------------------------------------------------------------
# Helper constants (match the Oct-23 live log scenario)
# ---------------------------------------------------------------------------

EQUITY = 10_000.0
SOL_QTY = 54
SOL_PRICE = 182.39
SOL_LEVERAGE = 1.0
SOL_NOTIONAL = SOL_QTY * SOL_PRICE          # 9,849.06
SOL_MARGIN = SOL_NOTIONAL / SOL_LEVERAGE    # 9,849.06

LT_QTY = 14
LT_PRICE = 3_509.69
LT_LEVERAGE = 5.0
LT_NOTIONAL = LT_QTY * LT_PRICE             # 49,135.66
LT_MARGIN = LT_NOTIONAL / LT_LEVERAGE       # 9,827.13

MAX_LEVERAGE = 5.0  # from config default


# ---------------------------------------------------------------------------
# Unit tests for the new check_account_exposure() method
# ---------------------------------------------------------------------------


class TestCheckAccountExposure:
    def setup_method(self) -> None:
        self.caps = RiskCapsValidator(max_leverage=MAX_LEVERAGE)

    def test_flat_book_no_violation(self) -> None:
        """Empty book: any reasonably-sized trade is fine."""
        self.caps.check_account_exposure(
            existing_notional=0.0,
            existing_margin=0.0,
            new_notional=9_849.06,
            new_margin=9_849.06,
            equity=EQUITY,
        )

    def test_margin_constraint_violated(self) -> None:
        """
        SOL already open.  Adding LT would push total margin to
        9,849 + 9,827 = 19,676 > equity (10,000).
        """
        with pytest.raises(CapBreachError, match="margin"):
            self.caps.check_account_exposure(
                existing_notional=SOL_NOTIONAL,
                existing_margin=SOL_MARGIN,
                new_notional=LT_NOTIONAL,
                new_margin=LT_MARGIN,
                equity=EQUITY,
            )

    def test_gross_leverage_violated(self) -> None:
        """
        Gross notional = 42,000 + 10,000 = 52,000 > 5.0x * 10,000 = 50,000
        while margin is 8,400 + 1,000 = 9,400 <= 10,000 (margin passes, gross leverage breaches).
        """
        with pytest.raises(CapBreachError, match="leverage|notional"):
            self.caps.check_account_exposure(
                existing_notional=42_000.0,
                existing_margin=8_400.0,   # e.g. 5x leverage
                new_notional=10_000.0,
                new_margin=1_000.0,       # e.g. 10x leverage
                equity=EQUITY,
            )

    def test_within_limits_single_position(self) -> None:
        """A single crypto 1x position within equity is fine."""
        self.caps.check_account_exposure(
            existing_notional=0.0,
            existing_margin=0.0,
            new_notional=9_849.06,
            new_margin=9_849.06 / 1.0,
            equity=EQUITY,
        )

    def test_equity_zero_raises(self) -> None:
        with pytest.raises(CapBreachError, match="quity"):
            self.caps.check_account_exposure(
                existing_notional=0.0,
                existing_margin=0.0,
                new_notional=100.0,
                new_margin=100.0,
                equity=0.0,
            )


# ---------------------------------------------------------------------------
# Integration test: RiskGuard rejects the LT trade when SOL is open
# ---------------------------------------------------------------------------


class TestGuardExposureRejection:
    """
    Full integration: guard.process_proposal() must reject the LT SELL when
    SOL is already open and total margin would exceed equity.
    Uses the same Redis mock as test_signing_isolation.py.
    """

    @pytest.fixture(autouse=True)
    def mock_redis(self) -> None:  # type: ignore[return]
        from unittest.mock import MagicMock, patch  # noqa: PLC0415

        fake_redis = MagicMock()
        fake_redis.get.return_value = None
        with (
            patch("login.upstox_login.get_redis_client", return_value=fake_redis),
            patch("risk_guard.killswitch.get_redis_client", return_value=fake_redis),
            patch("risk_guard.guard.get_redis_client", return_value=fake_redis),
        ):
            yield

    def _make_guard(self):  # type: ignore[return-annotation]
        from risk_guard.guard import RiskGuard  # noqa: PLC0415

        return RiskGuard()

    def test_lt_rejected_when_sol_open(self) -> None:
        guard = self._make_guard()
        decision, signed_order = guard.process_proposal(
            proposal={
                "proposal_id": "test_lt_001",
                "symbol": "LT",
                "strategy": "momentum",
                "side": "SELL",
                "qty": LT_QTY,
                "price": 3509.70,         # aligned to 0.05 tick size
                "sl": 3579.90,            # SL above for short, aligned to 0.05
                "tp": 3334.20,            # TP below, aligned to 0.05
                "product": "MIS",
                "segment": "EQUITY",
                "leverage": LT_LEVERAGE,
                "ts": "2026-11-18T11:00:00+05:30",
            },
            current_equity=EQUITY,
            current_daily_pnl=0.0,
            current_open_positions=1,
            available_cash=EQUITY - SOL_MARGIN,  # ~150 free cash
            open_positions_notional=SOL_NOTIONAL,
            open_positions_used_margin=SOL_MARGIN,
        )
        verdict = getattr(decision, "verdict", None)
        reason = getattr(decision, "reason", None)
        assert verdict == "REJECTED", f"Expected REJECTED, got {verdict}: {reason}"
        assert signed_order is None

    def test_lt_approved_on_empty_book(self) -> None:
        """Same LT trade on empty book passes (5x of 10k equity = 50k notional, just under cap)."""
        guard = self._make_guard()
        # Use qty=14, notional=49,135.80 which is 4.91x equity — within 5x cap
        decision, signed_order = guard.process_proposal(
            proposal={
                "proposal_id": "test_lt_002",
                "symbol": "LT",
                "strategy": "momentum",
                "side": "SELL",
                "qty": LT_QTY,
                "price": 3509.70,         # aligned to 0.05 tick size
                "sl": 3579.90,            # SL above for short, aligned to 0.05
                "tp": 3334.20,            # TP below, aligned to 0.05
                "product": "MIS",
                "segment": "EQUITY",
                "leverage": LT_LEVERAGE,
                "ts": "2026-11-18T11:00:00+05:30",
            },
            current_equity=EQUITY,
            current_daily_pnl=0.0,
            current_open_positions=0,
            available_cash=EQUITY,
            open_positions_notional=0.0,
            open_positions_used_margin=0.0,
        )
        verdict = getattr(decision, "verdict", None)
        # Should be APPROVED or SHRUNK (not REJECTED) since book is flat
        reason = getattr(decision, "reason", None)
        assert verdict in ("APPROVED", "SHRUNK"), (
            f"Expected APPROVED/SHRUNK on empty book, got {verdict}: {reason}"
        )

