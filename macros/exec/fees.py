


"""
exec/fees.py — Config-driven fee model and generic cost gate matching exchange rules.

Profiles:
1. equity_intraday (Upstox):
   - Brokerage: min(₹20, 0.06% per leg; cap binds at ₹33,333.33)
   - STT: 0.025% on sell leg
   - Exchange turnover charge (NSE): 0.00307% per side (incl. IPFT)
   - SEBI turnover charge: ₹10 per crore (0.0001%) per side
   - Stamp duty: 0.003% on buy leg
   - GST: 18% on (Brokerage + Exchange + SEBI)
   - DP charges: ₹0

2. equity_delivery (Upstox CNC):
   - Brokerage: ₹20 flat per order (both buy and sell)
   - STT: 0.1% on buy AND sell
   - Exchange turnover charge: 0.00345% per side
   - SEBI turnover charge: ₹10 per crore (0.0001%) per side
   - Stamp duty: 0.015% on buy leg
   - DP charges: ₹20 flat on sell leg
   - GST: 18% on (Brokerage + Exchange + SEBI + DP)

3. crypto (CoinDCX):
   - Config-driven from settings: taker_fee_pct, maker_fee_pct, gst_pct, tds_pct,
     funding_pct, slippage_pct.
   - If any required key is None -> logs `crypto_fees_unset` and raises CryptoFeesUnsetError.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from config import settings

logger = logging.getLogger(__name__)


class CryptoFeesUnsetError(ValueError):
    """Raised when crypto operations are attempted without required fee parameters configured."""
    pass


@dataclass(frozen=True)
class FeeBreakdown:
    brokerage: float
    stt: float
    exchange_charges: float
    sebi_charges: float
    gst: float
    stamp_duty: float
    dp_charges: float
    total_fee: float


@dataclass(frozen=True)
class CostGateResult:
    cost_pct: float
    stop_pct: float
    cost_R: float
    min_stop_pct: float
    expected_edge_R: float
    breakeven_p: float
    passed: bool
    reject_reason: str | None


def is_crypto_fee_configured() -> bool:
    """Return True if all mandatory CoinDCX fee parameters are configured in settings."""
    required = [
        settings.COINDCX_TAKER_FEE_PCT,
        settings.COINDCX_MAKER_FEE_PCT,
        settings.COINDCX_GST_PCT,
        settings.COINDCX_TDS_PCT,
        settings.COINDCX_SLIPPAGE_PCT,
    ]
    if any(k is None for k in required):
        logger.warning("crypto_fees_unset: CoinDCX fee schedule is incomplete.")
        return False
    return True


def calculate_round_trip_fees(
    buy_turnover: float,
    sell_turnover: float,
    product_profile: str = "equity_intraday",
    **kwargs: Any,
) -> FeeBreakdown:
    """
    Calculate exact round-trip fees across the three supported product profiles:
    - equity_intraday
    - equity_delivery
    - crypto
    """
    norm_profile = kwargs.get("product", product_profile).lower()

    if norm_profile in ("crypto", "equity_crypto"):
        if not is_crypto_fee_configured():
            logger.warning(
                "crypto_fees_unset: Cannot compute fees for unconfigured crypto profile."
            )
            raise CryptoFeesUnsetError("crypto_fees_unset")

        taker_pct = (settings.COINDCX_TAKER_FEE_PCT or 0.0) / 100.0
        gst_pct = (settings.COINDCX_GST_PCT or 0.0) / 100.0
        tds_pct = (settings.COINDCX_TDS_PCT or 0.0) / 100.0
        slippage_pct = (settings.COINDCX_SLIPPAGE_PCT or 0.0) / 100.0

        brokerage = taker_pct * (buy_turnover + sell_turnover)
        slippage = slippage_pct * (buy_turnover + sell_turnover)
        gst = gst_pct * brokerage
        tds = tds_pct * sell_turnover
        total = round(brokerage + gst + tds + slippage, 4)

        return FeeBreakdown(
            brokerage=round(brokerage, 4),
            stt=round(tds, 4),
            exchange_charges=round(slippage, 4),
            sebi_charges=0.0,
            gst=round(gst, 4),
            stamp_duty=0.0,
            dp_charges=0.0,
            total_fee=round(total, 2),
        )

    if norm_profile in ("equity_delivery", "delivery", "cnc"):
        # 1. Brokerage: ₹20 flat per order leg
        brokerage = 20.0 + 20.0

        # 2. STT: 0.1% on buy AND sell
        stt = 0.001 * (buy_turnover + sell_turnover)

        # 3. Exchange: 0.00345% on total turnover
        total_turnover = buy_turnover + sell_turnover
        exchange_charges = 0.0000345 * total_turnover

        # 4. SEBI: ₹10 per crore (0.0001%) on total turnover
        sebi_charges = 0.000001 * total_turnover

        # 5. Stamp duty: 0.015% on buy leg only
        stamp_duty = 0.00015 * buy_turnover

        # 6. DP charges: ₹20 flat on sell leg
        dp_charges = 20.0

        # 7. GST: 18% on (Brokerage + Exchange + SEBI + DP)
        taxable_base = brokerage + exchange_charges + sebi_charges + dp_charges
        gst = 0.18 * taxable_base

        total_fee = (
            brokerage
            + stt
            + exchange_charges
            + sebi_charges
            + stamp_duty
            + dp_charges
            + gst
        )

        return FeeBreakdown(
            brokerage=round(brokerage, 4),
            stt=round(stt, 4),
            exchange_charges=round(exchange_charges, 4),
            sebi_charges=round(sebi_charges, 4),
            gst=round(gst, 4),
            stamp_duty=round(stamp_duty, 4),
            dp_charges=round(dp_charges, 4),
            total_fee=round(total_fee, 2),
        )

    # Default: equity_intraday (MIS)
    brokerage_buy = min(20.0, 0.0006 * buy_turnover)
    brokerage_sell = min(20.0, 0.0006 * sell_turnover)
    total_brokerage = brokerage_buy + brokerage_sell

    stt = 0.00025 * sell_turnover
    total_turnover = buy_turnover + sell_turnover
    exchange_charges = 0.0000307 * total_turnover
    sebi_charges = 0.000001 * total_turnover
    stamp_duty = 0.00003 * buy_turnover
    dp_charges = 0.0

    gst = 0.18 * (total_brokerage + exchange_charges + sebi_charges)

    total_fee = (
        total_brokerage
        + stt
        + exchange_charges
        + sebi_charges
        + gst
        + stamp_duty
    )

    return FeeBreakdown(
        brokerage=round(total_brokerage, 4),
        stt=round(stt, 4),
        exchange_charges=round(exchange_charges, 4),
        sebi_charges=round(sebi_charges, 4),
        gst=round(gst, 4),
        stamp_duty=round(stamp_duty, 4),
        dp_charges=0.0,
        total_fee=round(total_fee, 2),
    )


def calculate_intraday_fees(
    buy_turnover: float,
    sell_turnover: float,
    segment: str = "EQUITY",
) -> FeeBreakdown:
    """Backward compatibility wrapper for intraday fee calculation."""
    profile = "crypto" if segment.upper() == "CRYPTO" else "equity_intraday"
    if profile == "crypto" and not is_crypto_fee_configured():
        # Fallback to legacy CoinDCX test paper defaults if explicit fees not set
        brokerage = 0.002 * (buy_turnover + sell_turnover)
        tds = 0.01 * sell_turnover
        return FeeBreakdown(
            brokerage=round(brokerage, 4),
            stt=round(tds, 4),
            exchange_charges=0.0,
            sebi_charges=0.0,
            gst=0.0,
            stamp_duty=0.0,
            dp_charges=0.0,
            total_fee=round(brokerage + tds, 4),
        )
    return calculate_round_trip_fees(buy_turnover, sell_turnover, profile)


def calculate_single_leg_fee(
    turnover: float,
    side: str,
    product: str = "MIS",
    segment: str = "EQUITY",
) -> float:
    """Calculate exact fee for a single executed order leg."""
    if segment.upper() == "CRYPTO":
        fee = 0.002 * turnover
        if side.upper() == "SELL":
            fee += 0.01 * turnover
        return round(fee, 2)

    is_delivery = product.upper() in ("CNC", "DELIVERY")
    is_sell = side.upper() == "SELL"

    if is_delivery:
        brokerage = 20.0
        exchange = 0.0000345 * turnover
        sebi = 0.000001 * turnover
        stt = 0.001 * turnover
        stamp = 0.00015 * turnover if not is_sell else 0.0
        dp = 20.0 if is_sell else 0.0
        gst = 0.18 * (brokerage + exchange + sebi + dp)
        total = brokerage + exchange + sebi + gst + stt + stamp + dp
        return round(total, 2)

    # Intraday MIS
    brokerage = min(20.0, 0.0006 * turnover)
    exchange = 0.0000307 * turnover
    sebi = 0.000001 * turnover
    gst = 0.18 * (brokerage + exchange + sebi)
    stt = 0.00025 * turnover if is_sell else 0.0
    stamp = 0.00003 * turnover if not is_sell else 0.0
    total = brokerage + exchange + sebi + gst + stt + stamp
    return round(total, 2)


# ── Generic Cost Gate ─────────────────────────────────────────────────────────

def calculate_expectancy(p: float, rr: float, c: float) -> float:
    """
    Calculate trade expectancy in R-multiples after transaction cost c (in R):
    E = p * (RR - c) - (1 - p) * (1 + c)
    """
    return p * (rr - c) - (1.0 - p) * (1.0 + c)


def calculate_breakeven_p(rr: float, c: float) -> float:
    """
    Calculate breakeven win rate p* where expectancy E = 0:
    p* = (1 + c) / (1 + RR)
    """
    if rr <= -1.0:
        return 1.0
    return (1.0 + c) / (1.0 + rr)


def evaluate_cost_gate(
    entry_price: float,
    sl_price: float | None = None,
    tp_price: float | None = None,
    qty: int = 1,
    product_profile: str = "equity_intraday",
    win_rate: float | None = None,
    max_cost_r: float | None = None,
    *,
    sl: float | None = None,
    tp: float | None = None,
) -> CostGateResult:
    """
    Generic cost gate evaluation applied across all strategies and allocators.

    Formulas:
    - entry_notional = entry_price * qty
    - stop_pct = |entry - sl| / entry
    - cost_pct = round_trip_cost / entry_notional
    - cost_R = cost_pct / stop_pct
    - min_stop_pct = cost_pct / max_cost_r
    - RR = |tp - entry| / |entry - sl|
    - E = p * (RR - cost_R) - (1 - p) * (1 + cost_R)
    - Veto if cost_R > max_cost_r or E <= 0
    """
    if sl_price is None and sl is not None:
        sl_price = sl
    if tp_price is None and tp is not None:
        tp_price = tp
    if sl_price is None or tp_price is None:
        raise ValueError("Both stop-loss (sl/sl_price) and take-profit (tp/tp_price) are required.")
    entry_notional = entry_price * qty
    if entry_notional <= 0:
        return CostGateResult(
            cost_pct=0.0,
            stop_pct=0.0,
            cost_R=float("inf"),
            min_stop_pct=float("inf"),
            expected_edge_R=0.0,
            breakeven_p=1.0,
            passed=False,
            reject_reason="size_below_min",
        )

    stop_distance = abs(entry_price - sl_price)
    if stop_distance <= 0:
        return CostGateResult(
            cost_pct=0.0,
            stop_pct=0.0,
            cost_R=float("inf"),
            min_stop_pct=float("inf"),
            expected_edge_R=0.0,
            breakeven_p=1.0,
            passed=False,
            reject_reason="edge_below_cost",
        )

    stop_pct = stop_distance / entry_price

    try:
        fees = calculate_round_trip_fees(entry_notional, entry_notional, product_profile)
        round_trip_cost = fees.total_fee
    except CryptoFeesUnsetError:
        return CostGateResult(
            cost_pct=0.0,
            stop_pct=stop_pct,
            cost_R=float("inf"),
            min_stop_pct=float("inf"),
            expected_edge_R=0.0,
            breakeven_p=1.0,
            passed=False,
            reject_reason="crypto_fees_unset",
        )

    cost_pct = round_trip_cost / entry_notional
    cost_R = cost_pct / stop_pct

    threshold_max_cost_r = max_cost_r if max_cost_r is not None else settings.MAX_COST_R
    min_stop_pct = cost_pct / threshold_max_cost_r

    target_distance = abs(tp_price - entry_price)
    rr = target_distance / stop_distance
    breakeven_p = calculate_breakeven_p(rr, cost_R)

    # Use prior p = 0.50 if not specified
    p = win_rate if win_rate is not None else 0.50
    expected_edge_R = calculate_expectancy(p, rr, cost_R)

    if cost_R > threshold_max_cost_r or expected_edge_R <= 0.0:
        return CostGateResult(
            cost_pct=cost_pct,
            stop_pct=stop_pct,
            cost_R=cost_R,
            min_stop_pct=min_stop_pct,
            expected_edge_R=expected_edge_R,
            breakeven_p=breakeven_p,
            passed=False,
            reject_reason="edge_below_cost",
        )

    return CostGateResult(
        cost_pct=cost_pct,
        stop_pct=stop_pct,
        cost_R=cost_R,
        min_stop_pct=min_stop_pct,
        expected_edge_R=expected_edge_R,
        breakeven_p=breakeven_p,
        passed=True,
        reject_reason=None,
    )
