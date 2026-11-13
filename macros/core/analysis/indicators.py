"""
core/analysis/indicators.py — Vectorized technical indicator library.

All functions accept plain Python lists or sequences of floats and return
floats (or lists of floats).  No external dependencies beyond stdlib; callers
in higher layers may wrap with pandas/numpy if desired.

Indicators implemented:
  - ATR   (Average True Range — Wilder's exponential smoothing)
  - VWAP  (Rolling/session Volume Weighted Average Price)
  - EMA   (Exponential Moving Average)
  - RSI   (Relative Strength Index — Wilder's method)
  - Donchian Range (rolling high/low channel)
  - ATR Volatility Bands (EMA ± k × ATR)
"""

from __future__ import annotations

from typing import NamedTuple
import math

# EMA-9/21/50, RSI/ATR-14, Donchian-20. MIN_BARS_REQUIRED = max + 1 = 51.
INDICATOR_WINDOWS: tuple[int, ...] = (9, 21, 50, 14, 20)
MIN_BARS_REQUIRED: int = max(INDICATOR_WINDOWS) + 1


class InsufficientBarsError(ValueError):
    """Raised when a symbol has fewer bars than MIN_BARS_REQUIRED after warm-up."""

    def __init__(self, symbol: str, needed: int, got: int) -> None:
        self.symbol = symbol
        self.needed = needed
        self.got = got
        super().__init__(f"compute_snapshot({symbol!r}): need at least {needed} bars, got {got}")


# ── helpers ───────────────────────────────────────────────────────────────────

def _require(seq: list[float], name: str, n: int) -> None:
    if len(seq) < n:
        raise ValueError(f"{name}: need at least {n} values, got {len(seq)}")


# ── ATR ───────────────────────────────────────────────────────────────────────

def atr(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int = 14,
    session_open_indices: set[int] | None = None,
) -> float:
    """
    Average True Range using Wilder's exponential smoothing.

    Returns the ATR for the *last* bar given the price history.
    Raises ValueError if fewer than ``period + 1`` bars are provided.

    Overnight gap rule: if index i is a session-open bar (IST date change vs the
    previous bar), true range is high-low only — |H-prev_close| and |L-prev_close|
    are excluded so the overnight gap does not inflate ATR.
    """
    n = len(highs)
    if n != len(lows) or n != len(closes):
        raise ValueError("highs, lows, closes must be the same length")
    _require(highs, "atr", period + 1)
    opens = session_open_indices or set()

    # True Ranges
    trs: list[float] = []
    for i in range(1, n):
        if i in opens:
            tr = highs[i] - lows[i]
        else:
            tr = max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
        trs.append(tr)

    # Seed: simple average of first `period` TRs
    atr_val = sum(trs[:period]) / period

    # Wilder smoothing for remaining bars
    for tr in trs[period:]:
        atr_val = (atr_val * (period - 1) + tr) / period

    return atr_val


def atr_series(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int = 14,
) -> list[float]:
    """Return a list of ATR values, one per bar (NaN-padded for first period bars)."""
    n = len(highs)
    if n != len(lows) or n != len(closes):
        raise ValueError("highs, lows, closes must be the same length")

    trs: list[float] = [float("nan")]  # first bar has no prior close
    for i in range(1, n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)

    result: list[float] = [float("nan")] * n
    if n < period + 1:
        return result

    # Seed
    atr_val = sum(trs[1 : period + 1]) / period
    result[period] = atr_val

    for i in range(period + 1, n):
        atr_val = (atr_val * (period - 1) + trs[i]) / period
        result[i] = atr_val

    return result


# ── EMA ───────────────────────────────────────────────────────────────────────

def ema(closes: list[float], period: int) -> float:
    """
    Exponential Moving Average for the last bar.
    Seeded with the simple average of the first ``period`` closes.
    """
    _require(closes, "ema", period)
    k = 2.0 / (period + 1)
    ema_val = sum(closes[:period]) / period
    for c in closes[period:]:
        ema_val = c * k + ema_val * (1 - k)
    return ema_val


def ema_series(closes: list[float], period: int) -> list[float]:
    """Return EMA series; first ``period - 1`` values are NaN."""
    n = len(closes)
    result: list[float] = [float("nan")] * n
    if n < period:
        return result
    k = 2.0 / (period + 1)
    ema_val = sum(closes[:period]) / period
    result[period - 1] = ema_val
    for i in range(period, n):
        ema_val = closes[i] * k + ema_val * (1 - k)
        result[i] = ema_val
    return result


# ── RSI ───────────────────────────────────────────────────────────────────────

def rsi(closes: list[float], period: int = 14) -> float:
    """
    Relative Strength Index (Wilder's method).
    Returns value in [0, 100].  Requires period + 1 closes minimum.
    """
    _require(closes, "rsi", period + 1)
    gains: list[float] = []
    losses: list[float] = []
    for i in range(1, len(closes)):
        delta = closes[i] - closes[i - 1]
        gains.append(max(delta, 0.0))
        losses.append(max(-delta, 0.0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1 + rs))


# ── VWAP ──────────────────────────────────────────────────────────────────────

def vwap(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    volumes: list[float],
) -> float:
    """
    Session VWAP: Σ(typical_price × volume) / Σ(volume).
    typical_price = (H + L + C) / 3
    """
    n = len(highs)
    if n != len(lows) or n != len(closes) or n != len(volumes):
        raise ValueError("All OHLCV lists must be the same length")
    if n == 0:
        raise ValueError("vwap: empty series")

    num = sum((highs[i] + lows[i] + closes[i]) / 3 * volumes[i] for i in range(n))
    den = sum(volumes)
    if den == 0:
        raise ValueError("vwap: total volume is zero")
    return num / den


# ── Donchian Range ────────────────────────────────────────────────────────────

class DonchianBand(NamedTuple):
    upper: float
    lower: float
    mid: float


def donchian(highs: list[float], lows: list[float], period: int = 20) -> DonchianBand:
    """Rolling Donchian channel for the last ``period`` bars."""
    _require(highs, "donchian", period)
    upper = max(highs[-period:])
    lower = min(lows[-period:])
    return DonchianBand(upper=upper, lower=lower, mid=(upper + lower) / 2)


# ── ATR Bands ─────────────────────────────────────────────────────────────────

class ATRBands(NamedTuple):
    upper: float
    lower: float
    mid: float
    atr_value: float


def atr_bands(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    ema_period: int = 20,
    atr_period: int = 14,
    k: float = 2.0,
) -> ATRBands:
    """
    ATR volatility bands: mid = EMA(close), upper/lower = mid ± k × ATR.
    """
    mid = ema(closes, ema_period)
    atr_val = atr(highs, lows, closes, atr_period)
    return ATRBands(
        upper=mid + k * atr_val,
        lower=mid - k * atr_val,
        mid=mid,
        atr_value=atr_val,
    )


# ── Bollinger Bands & Keltner Channels ────────────────────────────────────────

class BollingerBands(NamedTuple):
    upper: float
    lower: float
    mid: float


def bollinger_bands(closes: list[float], period: int = 20, num_std: float = 2.0) -> BollingerBands:
    """Standard Bollinger Bands (SMA ± num_std * std)."""
    _require(closes, "bollinger_bands", period)
    subset = closes[-period:]
    mid = sum(subset) / period
    variance = sum((x - mid) ** 2 for x in subset) / period
    std = math.sqrt(variance)
    return BollingerBands(
        upper=mid + num_std * std,
        lower=mid - num_std * std,
        mid=mid,
    )


class KeltnerChannels(NamedTuple):
    upper: float
    lower: float
    mid: float


def keltner_channels(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    ema_period: int = 20,
    atr_period: int = 14,
    mult: float = 1.5,
) -> KeltnerChannels:
    """Keltner Channels (EMA ± mult * ATR)."""
    mid = ema(closes, ema_period)
    atr_val = atr(highs, lows, closes, atr_period)
    return KeltnerChannels(
        upper=mid + mult * atr_val,
        lower=mid - mult * atr_val,
        mid=mid,
    )


# ── ADX (Average Directional Index) ───────────────────────────────────────────

def adx(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    period: int = 14,
) -> float:
    """
    Wilder's Average Directional Index (ADX).
    Returns ADX(period) value for the last bar [0, 100].
    """
    n = len(highs)
    if n != len(lows) or n != len(closes):
        raise ValueError("highs, lows, closes must be the same length")
    if n < period + 1:
        return 0.0

    trs: list[float] = []
    dm_plus: list[float] = []
    dm_minus: list[float] = []

    for i in range(1, n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        up_move = highs[i] - highs[i - 1]
        down_move = lows[i - 1] - lows[i]

        plus = up_move if (up_move > down_move and up_move > 0) else 0.0
        minus = down_move if (down_move > up_move and down_move > 0) else 0.0

        trs.append(tr)
        dm_plus.append(plus)
        dm_minus.append(minus)

    if len(trs) < period:
        return 0.0

    # Wilder smoothing seed
    sm_tr = sum(trs[:period])
    sm_plus = sum(dm_plus[:period])
    sm_minus = sum(dm_minus[:period])

    dx_list: list[float] = []
    di_plus = (100.0 * sm_plus / sm_tr) if sm_tr > 0 else 0.0
    di_minus = (100.0 * sm_minus / sm_tr) if sm_tr > 0 else 0.0
    di_sum = di_plus + di_minus
    dx = (100.0 * abs(di_plus - di_minus) / di_sum) if di_sum > 0 else 0.0
    dx_list.append(dx)

    for i in range(period, len(trs)):
        sm_tr = sm_tr - (sm_tr / period) + trs[i]
        sm_plus = sm_plus - (sm_plus / period) + dm_plus[i]
        sm_minus = sm_minus - (sm_minus / period) + dm_minus[i]

        di_plus = (100.0 * sm_plus / sm_tr) if sm_tr > 0 else 0.0
        di_minus = (100.0 * sm_minus / sm_tr) if sm_tr > 0 else 0.0
        di_sum = di_plus + di_minus
        dx = (100.0 * abs(di_plus - di_minus) / di_sum) if di_sum > 0 else 0.0
        dx_list.append(dx)

    if len(dx_list) < period:
        return dx_list[-1] if dx_list else 0.0

    # Smooth DX to get ADX
    adx_val = sum(dx_list[:period]) / period
    for dx_val in dx_list[period:]:
        adx_val = (adx_val * (period - 1) + dx_val) / period

    return adx_val


# ── Composite ─────────────────────────────────────────────────────────────────

class TechnicalSnapshot(NamedTuple):
    """Compact bundle of indicators for one symbol, used by regime & screener."""
    symbol: str
    ema_9: float
    ema_21: float
    ema_50: float
    rsi_14: float
    atr_14: float
    atr_pct: float      # atr_14 / last_close * 100
    vwap: float
    donchian: DonchianBand
    last_close: float
    # Extended indicator fields for 7 strategies
    # adx_14: None = not yet computed (< period+1 bars); strategies must fail-closed on None
    adx_14: float | None = None
    # daily_atr_pct: 0.0 = daily bars not supplied; strategies must fail-closed on 0.0
    daily_atr_pct: float = 0.0
    opening_range_high: float | None = None
    opening_range_low: float | None = None
    volume_ratio_20: float = 1.0
    ema_20: float = 0.0
    low: float = 0.0
    high: float = 0.0
    is_bullish_reversal: bool = False
    is_bearish_reversal: bool = False
    gap_pct: float = 0.0
    first_15m_volume_ratio: float = 1.0
    sector_rs_zscore: float = 0.0
    sector_bullish: bool = True
    bb_upper: float = 0.0
    bb_lower: float = 0.0
    keltner_upper: float = 0.0
    keltner_lower: float = 0.0
    is_squeeze: bool = False
    squeeze_released: bool = False
    momentum_12: float = 0.0
    sma_20: float = 0.0
    z_score_20: float = 0.0
    rsi_2: float = 50.0
    donchian_20_high: float = 0.0
    donchian_20_low: float = 0.0
    donchian_10_low: float = 0.0
    atr_14_daily: float = 0.0


def compute_snapshot(
    symbol: str,
    highs: list[float],
    lows: list[float],
    closes: list[float],
    volumes: list[float],
    *,
    opens: list[float] | None = None,
    today_highs: list[float] | None = None,
    today_lows: list[float] | None = None,
    today_closes: list[float] | None = None,
    today_volumes: list[float] | None = None,
    today_opens: list[float] | None = None,
    session_open_indices: set[int] | None = None,
    prior_close: float | None = None,
    daily_highs: list[float] | None = None,
    daily_lows: list[float] | None = None,
    daily_closes: list[float] | None = None,
    session_opens_at_0915: bool = True,
) -> TechnicalSnapshot:
    """
    Compute all standard indicators for one symbol in one pass.

    Trend/volatility (EMA, RSI, ATR, ADX, Donchian) use the concatenated warmup series.
    Session features (VWAP, opening range, day high/low, gap) use today only.
    Daily ATR% uses daily_highs/lows/closes if supplied (at least 15 bars required).
    Requires at least MIN_BARS_REQUIRED bars (largest indicator window + 1).
    """
    needed = MIN_BARS_REQUIRED
    if len(closes) < needed:
        raise InsufficientBarsError(symbol, needed, len(closes))
    lc = closes[-1]
    atr_val = atr(highs, lows, closes, 14, session_open_indices=session_open_indices)
    # ADX(14): computed from same warmup series. Returns None when insufficient bars
    # (adx() returns 0.0 for < period+1 bars; treat 0.0 as None for fail-closed gates)
    _adx_raw = adx(highs, lows, closes, 14)
    adx_14_val: float | None = _adx_raw if _adx_raw > 0.0 else None

    # Donchian channel is computed on preceding bars (excluding current bar) to detect true breakout
    prior_highs = highs[:-1] if len(highs) > 20 else highs
    prior_lows = lows[:-1] if len(lows) > 20 else lows
    dc = donchian(prior_highs, prior_lows, 20 if len(prior_highs) >= 20 else len(prior_highs))

    sess_h = today_highs if today_highs is not None else highs
    sess_l = today_lows if today_lows is not None else lows
    sess_c = today_closes if today_closes is not None else closes
    sess_v = today_volumes if today_volumes is not None else volumes
    sess_o = today_opens if today_opens is not None else opens
    vwap_val = vwap(sess_h, sess_l, sess_c, sess_v) if sess_h else lc

    # Opening range (09:15 to 09:30 IST): requires at least 3 completed session bars.
    # Skip OR if session did not open at 09:15 IST (e.g. special session / Muhurat).
    or_high = None
    or_low = None
    if session_opens_at_0915 and sess_h and len(sess_h) >= 3:
        or_high = max(sess_h[:3])
        or_low = min(sess_l[:3])
    day_high = max(sess_h) if sess_h else 0.0
    day_low = min(sess_l) if sess_l else 0.0
    gap_pct = 0.0
    if prior_close and prior_close > 0 and sess_o:
        gap_pct = (sess_o[0] - prior_close) / prior_close * 100.0

    # Daily ATR%: requires at least 15 daily bars. 0.0 = not supplied → strategies fail closed.
    daily_atr_val = 0.0
    daily_atr_pct_val = 0.0
    if daily_highs and daily_lows and daily_closes and len(daily_closes) >= 15:
        daily_atr_val = atr(daily_highs, daily_lows, daily_closes, 14)
        # Use prior regular session close (prior_close or daily_closes[-1])
        ref_close = prior_close if (prior_close and prior_close > 0) else daily_closes[-1]
        daily_atr_pct_val = (daily_atr_val / ref_close * 100.0) if ref_close > 0 else 0.0

    return TechnicalSnapshot(
        symbol=symbol,
        ema_9=ema(closes, 9),
        ema_21=ema(closes, 21),
        ema_50=ema(closes, 50),
        rsi_14=rsi(closes, 14),
        atr_14=atr_val,
        atr_pct=(atr_val / lc * 100) if lc > 0 else 0.0,
        vwap=vwap_val,
        donchian=dc,
        last_close=lc,
        adx_14=adx_14_val,
        daily_atr_pct=daily_atr_pct_val,
        atr_14_daily=daily_atr_val,
        opening_range_high=or_high,
        opening_range_low=or_low,
        high=day_high,
        low=day_low,
        gap_pct=gap_pct,
    )
