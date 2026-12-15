"""
core/backtest/engine.py — Deterministic event-driven backtesting engine.

Enforces Phase 7 requirements:
  - Parity with exec/fees.py (Upstox equity and exchange rules) and slippage.
  - No look-ahead bias: at bar t, only past bars [0 .. t] are provided to indicators/strategy.
  - Intraday rules parity: no entries after 15:00 IST, auto square-off at 15:20 IST.
  - SL / TP resolution on bar high/low.
  - Complete isolation: no broker, live verifier, or LLM imports.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Any

from core.analysis.indicators import compute_snapshot
from core.analysis.regime import RegimeClassifier
from core.backtest.metrics import BacktestMetrics, TradeRecord, compute_backtest_metrics
from core.strategies.base import BaseStrategy
from exec.fees import calculate_round_trip_fees

logger = logging.getLogger(__name__)


@dataclass
class BacktestPosition:
    symbol: str
    strategy_name: str
    side: str  # "BUY" (LONG) or "SELL" (SHORT)
    qty: int
    entry_price: float
    entry_time: datetime
    sl_price: float
    tp_price: float
    product: str = "equity_intraday"


class BacktestEngine:
    """
    Simulates execution of any BaseStrategy plugin over historical 5-minute candles.
    """

    def __init__(
        self,
        strategy: BaseStrategy,
        initial_capital: float = 100000.0,
        slippage_pct: float = 0.0005,  # 0.05% realistic default
        warmup_period: int = 51,       # Minimum bars required for EMA-50 & ATR
    ) -> None:
        self.strategy = strategy
        self.initial_capital = float(initial_capital)
        self.slippage_pct = float(slippage_pct)
        self.warmup_period = max(51, warmup_period)
        self.regime_classifier = RegimeClassifier()

    def run(
        self,
        symbol: str,
        candles: list[dict[str, Any]],
    ) -> BacktestMetrics:
        """
        Run the backtest over the candle sequence.

        Each candle must have:
          - 'timestamp' or 'ts' or 'time': datetime object (aware or naive)
          - 'open', 'high', 'low', 'close', 'volume': float
        """
        self.regime_classifier = RegimeClassifier()
        if len(candles) < self.warmup_period:
            logger.warning(
                "Insufficient candles for backtest (%d < %d)", len(candles), self.warmup_period
            )
            return compute_backtest_metrics([], self.initial_capital)

        # Normalize candle timestamps to datetime
        clean_candles: list[dict[str, Any]] = []
        for c in candles:
            raw_ts = c.get("timestamp") or c.get("ts") or c.get("time")
            if isinstance(raw_ts, str):
                try:
                    ts = datetime.fromisoformat(raw_ts)
                except ValueError:
                    ts = datetime.now(UTC)
            elif isinstance(raw_ts, datetime):
                ts = raw_ts
            else:
                ts = datetime.now(UTC)

            clean_candles.append(
                {
                    "ts": ts,
                    "open": float(c["open"]),
                    "high": float(c["high"]),
                    "low": float(c["low"]),
                    "close": float(c["close"]),
                    "volume": float(c.get("volume", 1000.0)),
                }
            )

        highs_all = [c["high"] for c in clean_candles]
        lows_all = [c["low"] for c in clean_candles]
        closes_all = [c["close"] for c in clean_candles]
        volumes_all = [c["volume"] for c in clean_candles]

        trades: list[TradeRecord] = []
        current_equity = self.initial_capital
        equity_curve: list[dict[str, Any]] = [
            {"ts": clean_candles[0]["ts"], "equity": current_equity}
        ]
        open_position: BacktestPosition | None = None
        last_exit_idx: int = -999
        last_trade_day: Any = None
        daily_trades_count: int = 0

        # ── Event-Driven Simulation Loop ───────────────────────────────────────
        for i in range(self.warmup_period - 1, len(clean_candles)):
            c = clean_candles[i]
            ts = c["ts"]
            o, h, l, cl = c["open"], c["high"], c["low"], c["close"]
            bar_time = ts.time() if hasattr(ts, "time") else time(10, 0)
            bar_day = ts.date() if hasattr(ts, "date") else str(ts)[:10]

            if bar_day != last_trade_day:
                last_trade_day = bar_day
                daily_trades_count = 0

            # ── 1. Check existing open position against Bar High/Low ──────────
            if open_position is not None:
                exited = False
                exit_price = 0.0
                exit_reason = ""

                # Market Close Square-Off rule (15:20 IST)
                if bar_time >= time(15, 20):
                    exited = True
                    exit_reason = "SQUAREOFF"
                    if open_position.side == "BUY":
                        exit_price = round(cl * (1.0 - self.slippage_pct), 2)
                    else:
                        exit_price = round(cl * (1.0 + self.slippage_pct), 2)

                # SL / TP order evaluation on bar high/low
                elif open_position.side == "BUY":
                    if l <= open_position.sl_price:
                        exited = True
                        exit_reason = "SL"
                        exit_price = round(
                            min(o, open_position.sl_price) * (1.0 - self.slippage_pct), 2
                        )
                    elif h >= open_position.tp_price:
                        exited = True
                        exit_reason = "TP"
                        exit_price = round(
                            max(o, open_position.tp_price) * (1.0 - self.slippage_pct), 2
                        )

                elif open_position.side == "SELL":
                    if h >= open_position.sl_price:
                        exited = True
                        exit_reason = "SL"
                        exit_price = round(
                            max(o, open_position.sl_price) * (1.0 + self.slippage_pct), 2
                        )
                    elif l <= open_position.tp_price:
                        exited = True
                        exit_reason = "TP"
                        exit_price = round(
                            min(o, open_position.tp_price) * (1.0 + self.slippage_pct), 2
                        )

                # Process Exit
                if exited:
                    pos = open_position
                    qty = pos.qty
                    entry_p = pos.entry_price

                    if pos.side == "BUY":
                        gross_pnl = round((exit_price - entry_p) * qty, 2)
                        buy_turnover = entry_p * qty
                        sell_turnover = exit_price * qty
                    else:
                        gross_pnl = round((entry_p - exit_price) * qty, 2)
                        buy_turnover = exit_price * qty
                        sell_turnover = entry_p * qty

                    fee_breakdown = calculate_round_trip_fees(
                        buy_turnover=buy_turnover,
                        sell_turnover=sell_turnover,
                        product=pos.product,
                        qty=qty,
                    )
                    fees = fee_breakdown.total_fee
                    net_pnl = round(gross_pnl - fees, 2)

                    current_equity = round(current_equity + net_pnl, 2)
                    trades.append(
                        TradeRecord(
                            symbol=symbol,
                            strategy_name=self.strategy.name,
                            side=pos.side,
                            entry_time=pos.entry_time,
                            exit_time=ts,
                            entry_price=entry_p,
                            exit_price=exit_price,
                            qty=qty,
                            gross_pnl=gross_pnl,
                            fees=fees,
                            net_pnl=net_pnl,
                            exit_reason=exit_reason,
                        )
                    )
                    equity_curve.append({"ts": ts, "equity": current_equity})
                    open_position = None
                    last_exit_idx = i

            # ── 2. Signal Generation (Only past bars [0 .. i] provided) ─────────
            # Security Gate 2: No Look-Ahead Bias. Indicators slice strictly up to i+1.
            # Anti-churning: require at least 3 bars (15m) cooldown after exit, and max 3 trades/day
            can_enter = (
                open_position is None
                and (i - last_exit_idx >= 3)
                and (daily_trades_count < 3)
                and (bar_time < time(15, 0))
            )
            if can_enter:
                sub_h = highs_all[: i + 1]
                sub_l = lows_all[: i + 1]
                sub_c = closes_all[: i + 1]
                sub_v = volumes_all[: i + 1]

                snapshot = compute_snapshot(symbol, sub_h, sub_l, sub_c, sub_v)
                regime = self.regime_classifier.classify([snapshot])

                if hasattr(self.strategy, "set_volume_context") and len(sub_v) >= 20:
                    recent_vol = sub_v[-1]
                    avg_vol = sum(sub_v[-20:]) / 20.0
                    self.strategy.set_volume_context(recent_vol, avg_vol)

                proposal = self.strategy.generate(symbol, snapshot, regime)

                if proposal is not None:
                    side = proposal.side.upper()
                    # Calculate entry price with slippage
                    if side == "BUY":
                        fill_price = round(cl * (1.0 + self.slippage_pct), 2)
                    else:
                        fill_price = round(cl * (1.0 - self.slippage_pct), 2)

                    # Dynamic sizing or fallback proposal qty
                    raw_qty = getattr(proposal, "requested_qty", getattr(proposal, "qty", 10))
                    qty = max(1, int(raw_qty))
                    # Protect against over-leverage: cap position size to ~20% of equity
                    max_allowed_qty = max(1, int((current_equity * 0.20) / fill_price))
                    qty = min(qty, max_allowed_qty)

                    if proposal.sl:
                        sl = round(proposal.sl, 2)
                    else:
                        sl = (
                            round(fill_price * 0.98, 2)
                            if side == "BUY"
                            else round(fill_price * 1.02, 2)
                        )

                    if proposal.tp:
                        tp = round(proposal.tp, 2)
                    else:
                        tp = (
                            round(fill_price * 1.04, 2)
                            if side == "BUY"
                            else round(fill_price * 0.96, 2)
                        )

                    supported = getattr(self.strategy, "supported_products", ["equity_intraday"])
                    default_prod = supported[0] if supported else "equity_intraday"
                    prod = getattr(proposal, "product", default_prod)
                    open_position = BacktestPosition(
                        symbol=symbol,
                        strategy_name=self.strategy.name,
                        side=side,
                        qty=qty,
                        entry_price=fill_price,
                        entry_time=ts,
                        sl_price=sl,
                        tp_price=tp,
                        product=prod,
                    )
                    daily_trades_count += 1

        # ── 3. Force Close at End of Dataset if position remained open ──────────
        if open_position is not None:
            last_c = clean_candles[-1]
            pos = open_position
            if pos.side == "BUY":
                exit_price = round(last_c["close"] * (1.0 - self.slippage_pct), 2)
                gross_pnl = round((exit_price - pos.entry_price) * pos.qty, 2)
                buy_turnover = pos.entry_price * pos.qty
                sell_turnover = exit_price * pos.qty
            else:
                exit_price = round(last_c["close"] * (1.0 + self.slippage_pct), 2)
                gross_pnl = round((pos.entry_price - exit_price) * pos.qty, 2)
                buy_turnover = exit_price * pos.qty
                sell_turnover = pos.entry_price * pos.qty

            fee_breakdown = calculate_round_trip_fees(
                buy_turnover=buy_turnover,
                sell_turnover=sell_turnover,
                product=pos.product,
                qty=pos.qty,
            )
            fees = fee_breakdown.total_fee
            net_pnl = round(gross_pnl - fees, 2)
            current_equity = round(current_equity + net_pnl, 2)

            trades.append(
                TradeRecord(
                    symbol=symbol,
                    strategy_name=self.strategy.name,
                    side=pos.side,
                    entry_time=pos.entry_time,
                    exit_time=last_c["ts"],
                    entry_price=pos.entry_price,
                    exit_price=exit_price,
                    qty=pos.qty,
                    gross_pnl=gross_pnl,
                    fees=fees,
                    net_pnl=net_pnl,
                    exit_reason="END_OF_DATA",
                )
            )
            equity_curve.append({"ts": last_c["ts"], "equity": current_equity})

        return compute_backtest_metrics(trades, self.initial_capital, equity_curve)
