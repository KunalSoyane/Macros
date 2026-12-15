"""
core/strategies/sector_rs.py — Sector Relative Strength (Sector RS) Strategy Plugin (v1.0.0).

Specification:
  - Supported products: equity_intraday only
  - Relative Strength (RS):
      * RS = r_stock(12 bars) - r_sector(12 bars)
      * z-score computed across scanned 5-10 symbols in sector
  - Signal Logic:
      * LONG:  z > 1.0  AND sector bullish (sector_bullish=True, BULLISH_TREND)
      * SHORT: z < -1.0 AND sector bearish (sector_bullish=False, BEARISH_TREND/RISK_OFF)
  - Stop Loss: 1.5 * ATR(15m)
  - Take Profit: 2R (Reward:Risk = 2.0)
  - Cost Gate:
      * Veto if cost_R > MAX_COST_R (0.25) or E <= 0 or stop_pct < min_stop_pct
  - Regime Filter:
      * Trend only (ADX(14) > 25.0). ADX 20-25 emits nothing.
      * Volatility: daily ATR% >= DAILY_ATR_MIN_PCT (2.0%)
"""

from __future__ import annotations

import logging
import math

try:
    from config import settings
except ImportError:
    try:
        from macros.config import settings
    except ImportError:
        settings = None

from core.analysis.indicators import TechnicalSnapshot
from core.analysis.regime import RegimeSnapshot
from core.strategies.base import BaseStrategy
from core.strategies.proposal import Proposal
from core.strategies.sizing import size_proposal
from exec.fees import evaluate_cost_gate

logger = logging.getLogger(__name__)

_TREND_REGIMES = frozenset({"BULLISH_TREND", "BEARISH_TREND", "RISK_OFF"})


def compute_cross_sectional_zscores(rs_by_symbol: dict[str, float]) -> dict[str, float]:
    """
    Compute cross-sectional z-score of relative strength across scanned symbols.
    """
    if len(rs_by_symbol) < 2:
        return {s: 0.0 for s in rs_by_symbol}

    vals = list(rs_by_symbol.values())
    mean_val = sum(vals) / len(vals)
    variance = sum((x - mean_val) ** 2 for x in vals) / len(vals)
    std_val = math.sqrt(variance)

    if std_val <= 1e-9:
        return {s: 0.0 for s in rs_by_symbol}

    return {s: (val - mean_val) / std_val for s, val in rs_by_symbol.items()}


class SectorRSStrategy(BaseStrategy):
    """
    Sector Relative Strength Strategy.
    """

    name = "sector_rs"
    version = "1.0.0"
    supported_products = ("equity_intraday",)

    def __init__(
        self,
        z_threshold: float = 1.0,
        atr_sl_mult: float = 1.5,
        rr_ratio: float = 2.0,
        equity: float = 1000.0,
        max_risk_pct: float = 2.0,
        max_leverage: float = 5.0,
        daily_atr_min_pct: float = 2.0,
        adx_min: float = 25.0,
    ) -> None:
        self.z_threshold = z_threshold
        self.atr_sl_mult = atr_sl_mult
        self.rr_ratio = rr_ratio
        self.equity = equity
        self.max_risk_pct = max_risk_pct
        self.max_leverage = max_leverage
        self.daily_atr_min_pct = daily_atr_min_pct
        self.adx_min = adx_min
        self._z_scores: dict[str, float] = {}

    def set_zscores(self, z_scores: dict[str, float]) -> None:
        """Inject externally computed cross-sectional z-scores."""
        self._z_scores = dict(z_scores)

    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        """
        Evaluate Sector RS signal on symbol.
        Returns Proposal or None.
        """
        self.last_reject = None

        # 1. Trading mode gate: intraday must be enabled
        if settings is not None and not getattr(settings, "INTRADAY_ENABLED", True):
            self.last_reject = "intraday_disabled"
            return None

        # 2. Product eligibility: equity_intraday only
        sym_upper = symbol.upper()
        if any(c in sym_upper for c in ("USDT", "BTC", "ETH", "SOL")):
            self.last_reject = "crypto_symbol"
            return None

        # 3. Regime gate: trend only (ADX(14) > 25.0)
        adx_val = snapshot.adx_14
        if adx_val is None:
            self.last_reject = "adx_none"
            return None  # fail closed
        if adx_val <= self.adx_min:
            self.last_reject = "adx_too_low"
            return None

        if regime.regime_label not in _TREND_REGIMES:
            self.last_reject = "regime_not_trend"
            return None

        # 4. Volatility filter: daily ATR% >= DAILY_ATR_MIN_PCT
        daily_atr_pct = snapshot.daily_atr_pct
        if daily_atr_pct == 0.0:
            self.last_reject = "daily_atr_zero"
            return None  # fail closed: daily bars not supplied
        if daily_atr_pct < self.daily_atr_min_pct:
            self.last_reject = "daily_atr_low"
            return None

        price = snapshot.last_close
        atr_val = getattr(snapshot, "atr_15m", None) or snapshot.atr_14
        if price <= 0 or atr_val <= 0:
            self.last_reject = "invalid_price_or_atr"
            return None

        # 5. Extract Relative Strength z-score
        z = self._z_scores.get(symbol, getattr(snapshot, "sector_rs_zscore", 0.0))
        sector_bullish = getattr(
            snapshot, "sector_bullish", regime.regime_label in ("BULLISH_TREND",)
        )

        stop_dist = self.atr_sl_mult * atr_val
        if stop_dist <= 0:
            self.last_reject = "zero_stop_dist"
            return None

        # 6. Directional RS signals:
        # LONG: z > 1.0 and sector bullish
        if (
            z > self.z_threshold
            and sector_bullish
            and regime.regime_label in ("BULLISH_TREND",)
        ):
            side = "BUY"
            entry_price = price
            sl = round(entry_price - stop_dist, 2)
            tp = round(entry_price + self.rr_ratio * stop_dist, 2)
        # SHORT: z < -1.0 and sector bearish
        elif (
            z < -self.z_threshold
            and not sector_bullish
            and regime.regime_label in ("BEARISH_TREND", "RISK_OFF")
        ):
            side = "SELL"
            entry_price = price
            sl = round(entry_price + stop_dist, 2)
            tp = round(entry_price - self.rr_ratio * stop_dist, 2)
        else:
            self.last_reject = "no_directional_signal"
            return None

        # 7. Cost Gate & min_stop_pct check
        gate = evaluate_cost_gate(
            entry_price=entry_price,
            sl=sl,
            tp=tp,
            product_profile="equity_intraday",
        )

        stop_pct = stop_dist / entry_price
        if not gate.passed or stop_pct < gate.min_stop_pct:
            self.last_reject = "cost_gate_fail"
            return None

        # 8. Sizing
        sizing = size_proposal(
            side=side,
            entry_price=entry_price,
            sl=sl,
            equity=self.equity,
            max_risk_pct=self.max_risk_pct,
            max_leverage=self.max_leverage,
            product="equity_intraday",
            rr=self.rr_ratio,
            cost_r=gate.cost_R,
        )

        if sizing.requested_qty <= 0:
            self.last_reject = "zero_qty"
            return None

        # Confidence: based on z-score magnitude [0.60, 0.95]
        z_factor = min(abs(z) / 3.0, 1.0)
        confidence = min(0.60 + 0.30 * z_factor, 0.95)

        return Proposal(
            strategy=self.name,
            symbol=symbol,
            side=side,
            entry_price=entry_price,
            sl=sl,
            tp=tp,
            requested_qty=sizing.requested_qty,
            risk_pct=sizing.risk_pct,
            confidence=round(confidence, 4),
            reasoning={
                "sector_rs_zscore": round(z, 3),
                "sector_bullish": sector_bullish,
                "atr_14": atr_val,
                "stop_dist": round(stop_dist, 2),
                "adx_14": adx_val,
                "cost_R": round(gate.cost_R, 4),
                "expected_edge_R": round(gate.expected_edge_R, 4),
                "breakeven_p": round(gate.breakeven_p, 4),
                "min_stop_pct": round(gate.min_stop_pct * 100.0, 4),
                "price": price,
            },
            regime_label=regime.regime_label,
            sector=getattr(snapshot, "sector", ""),
            product="equity_intraday",
            rr=self.rr_ratio,
            cost_r=gate.cost_R,
            p_star=gate.breakeven_p,
        )
