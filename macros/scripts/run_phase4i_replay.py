"""
scripts/run_phase4i_replay.py — Phase 4i Items 5-8: Risk-rule-enforced replay simulator.

Fixes Phase 4h replay (which bypassed RiskGuard entirely):
- Every entry routed through RiskGuard.process_proposal()
- Enforces: MAX_OPEN_POSITIONS, MAX_TRADES_PER_DAY, sector budget,
  daily loss limit freeze, equity floor, entry cutoff (15:00), 15:20 squareoff
- Tracks last_reject reasons per strategy for Item 7 audit
- Item 8: runs with MOMENTUM_BUY_REGIME_GATE=False (gate off) and True (gate on)
  and prints BUY vs SELL counts, win rates, expectancy for each setting

Usage (inside exec container or with test-db accessible):
    docker exec macros-macros-exec-1 python /app/scripts/run_phase4i_replay.py
"""
from __future__ import annotations

import math
import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test")
os.environ.setdefault("MACROS_ENV", "paper")
os.environ.setdefault("LIVE_TRADING_ARMED", "false")
os.environ.setdefault("LIVE_PHASE_L_CONFIRMED", "false")

from core.data.audit_guard import enforce_test_environment
from core.data.resampler import resample_1m_to_timeframe
from core.data.validator import CandleData
from core.analysis.indicators import compute_snapshot
from core.analysis.regime import RegimeClassifier
from core.analysis.screener import check_fee_viability
from core.strategies.momentum import MomentumStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.vwap_pullback import VWAPPullbackStrategy
from core.strategies.donchian_breakout import DonchianBreakoutStrategy
from core.strategies.squeeze_breakout import SqueezeBreakoutStrategy
from core.engine import DEFAULT_ACTIVE_INSTRUMENTS
from exec.fees import calculate_round_trip_fees
from exec.paper_broker import PaperBroker
from exec.verifier import verify_order_signature
from risk_guard.guard import RiskGuard
from risk_guard.caps import CapBreachError
from risk_guard.compliance import ComplianceValidator
from risk_guard.killswitch import KillSwitchMonitor
from login.upstox_login import get_redis_client

SECTOR_BY_SYMBOL: dict[str, str] = {
    d["symbol"]: str(d.get("sector", "OTHER"))
    for d in DEFAULT_ACTIVE_INSTRUMENTS
    if isinstance(d, dict) and "symbol" in d
}

IST = timezone(timedelta(hours=5, minutes=30))
SLIPPAGE_PCT = 0.0005

SESSION_DATES = [
    "2026-11-09",
    "2026-11-11",
    "2026-11-12",
    "2026-11-18",
    "2026-11-20",
    "2026-11-23",
]


def prepare_signal_bars(candles_1m: list[CandleData], cur_t: datetime) -> list[CandleData]:
    c_slice = [c for c in candles_1m if c.ts < cur_t]
    return resample_1m_to_timeframe(c_slice, timeframe="5m", exclude_in_progress=True, now=cur_t)


def compute_next_bar_entry(
    candles_1m: list[CandleData],
    cur_t: datetime,
    side: str,
    prop_entry: float,
    prop_sl: float,
    prop_tp: float,
) -> tuple[datetime, float, float, float] | None:
    next_end = cur_t + timedelta(minutes=5)
    next_bars = [c for c in candles_1m if cur_t <= c.ts < next_end]
    if not next_bars:
        return None
    next_open = float(next_bars[0].open)
    side_u = side.upper()
    if side_u == "BUY":
        fill_px = round(next_open * (1.0 + SLIPPAGE_PCT), 2)
        sl_dist = max(0.01, prop_entry - prop_sl)
        tp_dist = max(0.01, prop_tp - prop_entry)
        sl = round(fill_px - sl_dist, 2)
        tp = round(fill_px + tp_dist, 2)
    else:
        fill_px = round(next_open * (1.0 - SLIPPAGE_PCT), 2)
        sl_dist = max(0.01, prop_sl - prop_entry)
        tp_dist = max(0.01, prop_entry - prop_tp)
        sl = round(fill_px + sl_dist, 2)
        tp = round(fill_px - tp_dist, 2)
    return cur_t, fill_px, sl, tp


def check_bar_exit(
    side: str, sl: float, tp: float, bar_low: float, bar_high: float
) -> tuple[str, float] | None:
    side_u = side.upper()
    if side_u == "BUY":
        if bar_low <= sl:
            return "SL", round(sl * (1.0 - SLIPPAGE_PCT), 2)
        if bar_high >= tp:
            return "TP", round(tp * (1.0 - SLIPPAGE_PCT), 2)
    else:
        if bar_high >= sl:
            return "SL", round(sl * (1.0 + SLIPPAGE_PCT), 2)
        if bar_low <= tp:
            return "TP", round(tp * (1.0 + SLIPPAGE_PCT), 2)
    return None


def load_candles_with_warmup(target_date: str, lookback_days: int = 25) -> dict[str, list[CandleData]]:
    from sqlalchemy import text
    from core.data.db import get_db_session

    start_dt = (datetime.strptime(target_date, "%Y-%m-%d") - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    sql = text("""
        SELECT i.symbol, c.ts, c.open, c.high, c.low, c.close, c.volume
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m'
          AND DATE(c.ts AT TIME ZONE 'Asia/Kolkata') >= :start_dt
          AND DATE(c.ts AT TIME ZONE 'Asia/Kolkata') <= :target_date
          AND i.is_active = true
          AND i.segment = 'EQUITY'
        ORDER BY i.symbol, c.ts ASC
    """)
    by_sym: dict[str, list[CandleData]] = defaultdict(list)
    with get_db_session() as session:
        rows = session.execute(sql, {"start_dt": start_dt, "target_date": target_date}).fetchall()
    for sym, ts, o, h, l, c, v in rows:
        by_sym[sym].append(
            CandleData(symbol=sym, ts=ts, open=float(o), high=float(h), low=float(l), close=float(c), volume=float(v), interval="1m")
        )
    return dict(by_sym)


def build_daily_ohlc(
    candles_by_sym: dict[str, list[CandleData]], target_date: str
) -> dict[str, tuple[list[float], list[float], list[float]]]:
    """Aggregate prior-day 1m candles (< target_date IST) into daily (highs, lows, closes) with zero lookahead."""
    daily_out: dict[str, tuple[list[float], list[float], list[float]]] = {}
    for sym, c_list in candles_by_sym.items():
        by_day: dict[str, list[CandleData]] = defaultdict(list)
        for c in c_list:
            d_str = c.ts.astimezone(IST).strftime("%Y-%m-%d")
            if d_str < target_date:
                by_day[d_str].append(c)
        highs: list[float] = []
        lows: list[float] = []
        closes: list[float] = []
        for d_str in sorted(by_day.keys()):
            day_bars = by_day[d_str]
            highs.append(max(b.high for b in day_bars))
            lows.append(min(b.low for b in day_bars))
            closes.append(float(day_bars[-1].close))
        daily_out[sym] = (highs, lows, closes)
    return daily_out


def sync_core_settings() -> dict[str, Any]:
    """Match core container effective settings (C1) so standalone replay has zero config drift."""
    import config as _cfg_mod

    overrides = {
        "MULTIDAY_ENABLED": True,
        "STRATEGY_ORB_ENABLED": False,
        "KRONOS_ENABLED": False,
    }
    for k, v in overrides.items():
        try:
            object.__setattr__(_cfg_mod.settings, k, v)
        except Exception:
            pass
    return overrides


def _close_trade(sym: str, pos: dict[str, Any], exit_px: float, exit_ts: datetime, reason: str) -> dict[str, Any]:
    qty = pos["qty"]
    entry_px = pos["entry"]
    side = pos["side"]
    gross = (exit_px - entry_px) * qty if side == "BUY" else (entry_px - exit_px) * qty
    fees = calculate_round_trip_fees(entry_px * qty, exit_px * qty, side, product="equity_intraday", segment="EQUITY").total_fee
    net = gross - fees
    risk_1r = max(0.01, abs(entry_px - pos["sl"]) * qty)
    net_r = net / risk_1r
    return {
        "symbol": sym, "strategy": pos["strategy"], "side": side, "qty": qty,
        "signal_ts": pos["signal_ts"], "entry_bar_ts": pos["entry_bar_ts"],
        "entry_px": entry_px, "sl": pos["sl"], "tp": pos["tp"],
        "exit_bar_ts": exit_ts, "exit_px": exit_px, "reason": reason,
        "gross": round(gross, 2), "fees": round(fees, 2), "net": round(net, 2),
        "risk_1r": round(risk_1r, 2), "net_R": round(net_r, 4),
    }


class _FakeKillswitch:
    """Stateful in-process killswitch substitute for replay (no real Redis writes)."""
    def __init__(self) -> None:
        self._frozen = False
        self._reason = ""

    def freeze(self, reason: str) -> None:
        self._frozen = True
        self._reason = reason

    def evaluate_state(self, equity: float, daily_pnl: float) -> tuple[bool, str]:
        return self._frozen, self._reason


class _InMemoryRedis:
    """Minimal Redis-compatible stub for in-memory replay RiskGuard state (never touches prod)."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self._store.get(key)

    def set(self, key: str, value: Any, ex: int | None = None) -> bool:
        self._store[key] = str(value)
        return True

    def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self._store:
                del self._store[k]
                n += 1
        return n


class ReplayRiskGuard:
    """
    Routes every replay entry through the real RiskGuard.process_proposal()
    and PaperBroker signature/compliance/slippage checks.
    Enforces: MAX_OPEN_POSITIONS=3, MAX_TRADES_PER_DAY=6, sector budget 3%,
              daily loss limit freeze, equity floor, entry cutoff 15:00, per-symbol guard.
    """
    MAX_OPEN = 3
    MAX_DAILY = 6

    def __init__(
        self,
        equity: float,
        daily_loss_limit: float,
        equity_floor: float,
        redis_client: Any | None = None,
    ) -> None:
        self.equity = equity
        self.daily_loss_limit = daily_loss_limit
        self.equity_floor = equity_floor
        self.daily_trades = 0
        self.open_positions: dict[str, dict[str, Any]] = {}
        self.cur_equity = equity
        self.daily_pnl = 0.0
        self._frozen = False
        self._freeze_reason = ""
        self.rejections: dict[str, list[str]] = defaultdict(list)  # strategy -> reasons
        self._redis = redis_client or _InMemoryRedis()
        self.guard = RiskGuard(redis_client=self._redis)
        self.guard._db_available = False  # Keep replay decisions in-memory unless DB session is desired
        self.guard.caps.max_open_positions = self.MAX_OPEN
        self.guard.caps.max_daily_trades = self.MAX_DAILY
        self.guard.caps.max_sector_risk_pct = 3.0
        self.guard.killswitch.daily_loss_limit = daily_loss_limit
        self.guard.killswitch.equity_floor = equity_floor
        # C2: Disable wall-clock time.time() rate throttling in deterministic replay
        self.guard.compliance.max_orders_per_sec = 1000
        self.paper_broker = PaperBroker(slippage_pct=SLIPPAGE_PCT)
        self._compliance = ComplianceValidator()
        self._compliance.max_orders_per_sec = 1000
        self.last_signed_order: dict[str, Any] | None = None

    def _reject(self, strategy: str, reason: str) -> str:
        self.rejections[strategy].append(reason)
        return reason

    def try_entry(
        self,
        sym: str,
        strategy: str,
        side: str,
        qty: int,
        price: float,
        sl: float,
        tp: float,
        cur_t: datetime,
    ) -> bool:
        """Route proposal through real RiskGuard.process_proposal(); return True if approved."""
        self.last_signed_order = None
        if self._frozen:
            self._reject(strategy, f"frozen:{self._freeze_reason}")
            return False

        # Per-symbol guard: do not stack duplicate open position in same symbol
        if sym in self.open_positions:
            self._reject(strategy, "already_open_sym")
            return False

        if qty <= 0:
            self._reject(strategy, "zero_qty")
            return False

        sym_sector = SECTOR_BY_SYMBOL.get(sym, "OTHER")
        sector_risk = sum(
            abs(p["entry"] - p["sl"]) * p["qty"]
            for p in self.open_positions.values()
            if p.get("sector", "OTHER") == sym_sector
        )
        open_notional = sum(p["entry"] * p["qty"] for p in self.open_positions.values())
        open_margin = open_notional / 5.0

        proposal = {
            "proposal_id": f"rep_{sym}_{self.daily_trades}_{int(cur_t.timestamp())}",
            "symbol": sym,
            "strategy": strategy,
            "side": side.upper(),
            "qty": int(qty),
            "price": float(price),
            "sl": float(sl),
            "tp": float(tp),
            "product": "MIS",
            "segment": "EQUITY",
            "leverage": 5.0,
            "order_type": "MARKET",
            "source": "upstox_live",
            "current_daily_trades": self.daily_trades,
            "sector_risk": sector_risk,
            "check_sector_budget": True,
        }
        decision, signed_order = self.guard.process_proposal(
            proposal=proposal,
            current_equity=self.cur_equity,
            current_daily_pnl=self.daily_pnl,
            current_open_positions=len(self.open_positions),
            available_cash=max(0.0, self.cur_equity - open_margin),
            open_positions_notional=open_notional,
            open_positions_used_margin=open_margin,
            current_time=cur_t,
        )
        frozen_now, freeze_why = self.guard.killswitch.is_frozen()
        if frozen_now:
            self._frozen = True
            self._freeze_reason = freeze_why or decision.reason

        if decision.verdict == "REJECTED" or signed_order is None:
            self._reject(strategy, decision.reason)
            return False

        signed_order["sector"] = sym_sector
        self.last_signed_order = signed_order
        return True

    def execute_paper_fill(
        self,
        signed_order: dict[str, Any],
        next_bar_open: float,
    ) -> tuple[float, float, float, int]:
        """Route approved signed order through PaperBroker signature, compliance, slippage, and SL/TP re-anchoring."""
        verify_order_signature(signed_order)
        side = str(signed_order["side"]).upper()
        qty = int(signed_order["qty"])
        self._compliance.validate_product_side(side, str(signed_order.get("product", "MIS")))
        self._compliance.validate_leverage(float(signed_order.get("leverage", 5.0)), str(signed_order.get("segment", "EQUITY")))

        slip = self.paper_broker.slippage_pct
        fill_px = round(next_bar_open * (1.0 + slip), 2) if side == "BUY" else round(next_bar_open * (1.0 - slip), 2)
        orig_px = float(signed_order["price"])
        orig_sl = float(signed_order["sl"])
        orig_tp = float(signed_order["tp"])
        if side == "BUY":
            sl = round(fill_px - max(0.01, orig_px - orig_sl), 2)
            tp = round(fill_px + max(0.01, orig_tp - orig_px), 2)
        else:
            sl = round(fill_px + max(0.01, orig_sl - orig_px), 2)
            tp = round(fill_px - max(0.01, orig_px - orig_tp), 2)
        return fill_px, sl, tp, qty

    def record_fill(self, sym: str, pos: dict[str, Any]) -> None:
        if "sector" not in pos:
            pos["sector"] = SECTOR_BY_SYMBOL.get(sym, "OTHER")
        self.open_positions[sym] = pos
        self.daily_trades += 1

    def record_exit(self, sym: str, net_pnl: float) -> None:
        self.open_positions.pop(sym, None)
        self.daily_pnl += net_pnl
        self.cur_equity += net_pnl

    def reset_day(self, equity: float) -> None:
        self.cur_equity = equity
        self.daily_pnl = 0.0
        self.daily_trades = 0
        self.open_positions = {}
        self._frozen = False
        self._freeze_reason = ""
        self._redis.delete("macros:freeze:kill_switch")


def run_session(
    date_str: str,
    equity: float,
    max_cost_r: float = 0.25,
    daily_loss_limit: float | None = None,
    equity_floor: float | None = None,
    buy_regime_gate: bool = False,
) -> dict[str, Any] | None:
    candles_by_sym = load_candles_with_warmup(date_str)
    if not candles_by_sym:
        return None
    daily_ohlc = build_daily_ohlc(candles_by_sym, date_str)

    dll = daily_loss_limit if daily_loss_limit is not None else equity * 0.10
    floor = equity_floor if equity_floor is not None else equity * 0.80

    guard = ReplayRiskGuard(equity=equity, daily_loss_limit=dll, equity_floor=floor)

    strategies = [
        MomentumStrategy(equity=equity),
        MeanReversionStrategy(equity=equity),
        VWAPPullbackStrategy(equity=equity),
        DonchianBreakoutStrategy(equity=equity),
        SqueezeBreakoutStrategy(equity=equity),
    ]
    clf = RegimeClassifier()

    # Patch MOMENTUM_BUY_REGIME_GATE for this session run
    import config as _cfg_mod
    orig_gate = getattr(_cfg_mod.settings, "_momentum_buy_regime_gate_override", None)
    try:
        # Monkey-patch for the duration of this session (flag-only, not env-persisted)
        object.__setattr__(_cfg_mod.settings, "MOMENTUM_BUY_REGIME_GATE", buy_regime_gate)
    except Exception:
        pass  # Settings may be frozen; will fall back to env var

    cycles_run = 0
    total_props = 0
    fee_evals = 0
    fee_pass = 0
    fee_rej = 0
    closed_trades: list[dict[str, Any]] = []
    equity_curve = [equity]
    mtm_equity_curve = [equity]
    realized_timeline: list[tuple[str, float, float]] = []
    errors = 0
    per_strategy_props: dict[str, int] = defaultdict(int)
    per_strategy_last_reject: dict[str, list[str]] = defaultdict(list)
    cost_gate_samples: list[dict[str, Any]] = []
    buy_count = 0
    sell_count = 0
    freeze_fired = False
    freeze_time: str | None = None

    start_dt = datetime.strptime(f"{date_str} 09:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    end_dt = datetime.strptime(f"{date_str} 15:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    sq_dt = datetime.strptime(f"{date_str} 15:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)

    def _record_mtm(bar_start: datetime) -> None:
        unr = 0.0
        for s_open, pos in guard.open_positions.items():
            bars_now = [c for c in candles_by_sym.get(s_open, []) if c.ts <= bar_start]
            if bars_now:
                mark = float(bars_now[-1].close)
                unr += (mark - pos["entry"]) * pos["qty"] if pos["side"] == "BUY" else (pos["entry"] - mark) * pos["qty"]
        mtm_equity_curve.append(guard.cur_equity + unr)

    def _process_exits_for_bar(bar_start: datetime) -> None:
        nonlocal freeze_fired, freeze_time
        bar_end = bar_start + timedelta(minutes=5)
        for sym in list(guard.open_positions.keys()):
            pos = guard.open_positions[sym]
            bars_now = [c for c in candles_by_sym.get(sym, []) if bar_start <= c.ts < bar_end]
            if not bars_now:
                continue
            bar_hi = max(c.high for c in bars_now)
            bar_lo = min(c.low for c in bars_now)
            hit = check_bar_exit(pos["side"], pos["sl"], pos["tp"], bar_lo, bar_hi)
            if hit is not None:
                reason, exit_px = hit
                tr = _close_trade(sym, pos, exit_px, bar_start, reason)
                guard.record_exit(sym, tr["net"])
                equity_curve.append(guard.cur_equity)
                realized_timeline.append((bar_start.strftime("%H:%M"), round(guard.daily_pnl, 2), round(guard.cur_equity, 2)))
                closed_trades.append(tr)
                for strat in strategies:
                    strat.equity = guard.cur_equity
                # Check freeze post-exit
                if (guard.daily_pnl <= -dll or guard.cur_equity <= floor) and not freeze_fired:
                    guard._frozen = True
                    guard._freeze_reason = "loss_limit_or_floor_post_exit"
                    freeze_fired = True
                    freeze_time = bar_start.strftime("%H:%M")
        _record_mtm(bar_start)

    t0 = time.time()
    cur_t = start_dt
    while cur_t <= end_dt:
        cycles_run += 1
        cycle_proposals = []

        for sym, c_list in candles_by_sym.items():
            bars_5m = prepare_signal_bars(c_list, cur_t)
            if len(bars_5m) < 51:
                continue
            try:
                dh, dl, dc = daily_ohlc.get(sym, ([], [], []))
                snap = compute_snapshot(
                    sym,
                    highs=[b.high for b in bars_5m],
                    lows=[b.low for b in bars_5m],
                    closes=[b.close for b in bars_5m],
                    volumes=[b.volume for b in bars_5m],
                    opens=[b.open for b in bars_5m],
                    daily_highs=dh,
                    daily_lows=dl,
                    daily_closes=dc,
                )
                reg = clf.classify([snap], symbol=sym)
            except Exception:
                errors += 1
                continue

            fee_evals += 1
            viab = check_fee_viability(
                price=snap.last_close,
                atr=snap.atr_14,
                equity=guard.cur_equity,
                max_cost_r=max_cost_r,
                product="equity_intraday",
            )
            if len(cost_gate_samples) < 5:
                sr = viab.size_result
                cost_gate_samples.append({
                    "sym": sym, "t": cur_t.strftime("%H:%M"),
                    "price": round(snap.last_close, 2), "atr": round(snap.atr_14, 4),
                    "equity": round(guard.cur_equity, 2), "stop_pct": round(sr.stop_pct, 5),
                    "qty": sr.qty, "notional": round(sr.notional, 2),
                    "fees": round(sr.fees, 2), "fee_R": round(sr.fee_R, 4), "viable": viab.viable,
                })
            if not viab.viable:
                fee_rej += 1
                continue
            fee_pass += 1

            for strat in strategies:
                strat.equity = guard.cur_equity
                prop = strat.generate(sym, snap, reg)
                if prop is not None:
                    total_props += 1
                    per_strategy_props[strat.name] += 1
                    cycle_proposals.append((prop, viab.size_result.qty))
                else:
                    if hasattr(strat, "last_reject") and strat.last_reject:
                        per_strategy_last_reject[strat.name].append(strat.last_reject)

        # Sort by confidence, top 2 per cycle
        cycle_proposals.sort(key=lambda x: x[0].confidence, reverse=True)
        for prop, qty in cycle_proposals[:2]:
            sym = prop.symbol
            approved = guard.try_entry(
                sym=sym, strategy=prop.strategy, side=prop.side,
                qty=qty, price=prop.entry_price, sl=prop.sl, tp=prop.tp, cur_t=cur_t,
            )
            if not approved:
                continue

            signed = guard.last_signed_order
            next_end = cur_t + timedelta(minutes=5)
            next_bars = [c for c in candles_by_sym.get(sym, []) if cur_t <= c.ts < next_end]
            if not next_bars or signed is None:
                continue

            fill_px, sl, tp, approved_qty = guard.execute_paper_fill(signed, float(next_bars[0].open))
            pos = {
                "strategy": prop.strategy, "side": prop.side.upper(),
                "qty": approved_qty, "signal_ts": cur_t, "entry_bar_ts": cur_t,
                "entry": fill_px, "sl": sl, "tp": tp,
            }
            guard.record_fill(sym, pos)
            if prop.side.upper() == "BUY":
                buy_count += 1
            else:
                sell_count += 1

        if guard._frozen and not freeze_fired:
            freeze_fired = True
            freeze_time = cur_t.strftime("%H:%M")

        _process_exits_for_bar(cur_t)
        cur_t += timedelta(minutes=5)

    # 15:05..15:15 bar exits
    while cur_t < sq_dt:
        _process_exits_for_bar(cur_t)
        cur_t += timedelta(minutes=5)

    # 15:20 squareoff
    for sym, pos in list(guard.open_positions.items()):
        c_day = [c for c in candles_by_sym.get(sym, []) if c.ts <= sq_dt]
        raw_px = float(c_day[-1].close) if c_day else pos["entry"]
        exit_px = round(raw_px * (1.0 - SLIPPAGE_PCT), 2) if pos["side"] == "BUY" else round(raw_px * (1.0 + SLIPPAGE_PCT), 2)
        tr = _close_trade(sym, pos, exit_px, sq_dt, "squareoff")
        guard.record_exit(sym, tr["net"])
        equity_curve.append(guard.cur_equity)
        realized_timeline.append((sq_dt.strftime("%H:%M"), round(guard.daily_pnl, 2), round(guard.cur_equity, 2)))
        closed_trades.append(tr)
        if (guard.daily_pnl <= -dll or guard.cur_equity <= floor) and not freeze_fired:
            guard._frozen = True
            freeze_fired = True
            freeze_time = sq_dt.strftime("%H:%M")
    _record_mtm(sq_dt)

    def _calc_dd(curve: list[float]) -> float:
        pk = curve[0]
        mdd = 0.0
        for val in curve:
            if val > pk:
                pk = val
            dd = (pk - val) / pk if pk > 0 else 0.0
            if dd > mdd:
                mdd = dd
        return round(mdd * 100, 2)

    max_dd_real = _calc_dd(equity_curve)
    max_dd_mtm = _calc_dd(mtm_equity_curve)

    # Restore gate
    try:
        object.__setattr__(_cfg_mod.settings, "MOMENTUM_BUY_REGIME_GATE", False)
    except Exception:
        pass

    return {
        "date": date_str,
        "cycles": cycles_run,
        "fee_evals": fee_evals,
        "fee_pass": fee_pass,
        "fee_rej": fee_rej,
        "props": total_props,
        "per_strategy_props": dict(per_strategy_props),
        "rejections": dict(guard.rejections),
        "per_strategy_last_reject": dict(per_strategy_last_reject),
        "trades": closed_trades,
        "max_dd_pct": max_dd_real,
        "max_dd_mtm_pct": max_dd_mtm,
        "errors": errors,
        "dur": round(time.time() - t0, 2),
        "buy_count": buy_count,
        "sell_count": sell_count,
        "freeze_fired": freeze_fired,
        "freeze_time": freeze_time,
        "realized_timeline": realized_timeline,
        "cost_gate_samples": cost_gate_samples,
        "final_equity": guard.cur_equity,
        "daily_pnl": guard.daily_pnl,
    }


def summarize_trades(trades: list[dict[str, Any]], label: str) -> None:
    n = len(trades)
    print(f"\n=== SUMMARY: {label} (N={n} trades) ===")
    if n == 0:
        print("  No trades executed.")
        return
    r_vals = [t["net_R"] for t in trades]
    wins = [t for t in trades if t["net"] > 0]
    losses = [t for t in trades if t["net"] <= 0]
    win_rate = (len(wins) / n) * 100.0
    mean_r = sum(r_vals) / n
    std_r = math.sqrt(sum((r - mean_r) ** 2 for r in r_vals) / max(1, n - 1)) if n > 1 else 0.0
    se_r = std_r / math.sqrt(n) if n > 0 else 0.0
    t_crit = 1.96 if n >= 30 else 2.13
    ci_lo = mean_r - t_crit * se_r
    ci_hi = mean_r + t_crit * se_r
    gross_win = sum(t["net"] for t in wins)
    gross_loss = abs(sum(t["net"] for t in losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else float("inf")
    tot_gross = sum(t["gross"] for t in trades)
    tot_fees = sum(t["fees"] for t in trades)
    tot_net = sum(t["net"] for t in trades)
    print(f"  Win Rate: {win_rate:.1f}% ({len(wins)}/{n}) | Expectancy: {mean_r:+.3f}R (std={std_r:.3f}R)")
    print(f"  95% CI on Expectancy: [{ci_lo:+.3f}R, {ci_hi:+.3f}R] -> {'WITHIN NOISE (0 in CI)' if ci_lo <= 0 <= ci_hi else 'SIGNIFICANT'}")
    print(f"  Profit Factor: {pf:.2f} | Gross: {tot_gross:+.2f} | Fees: {tot_fees:.2f} | Net: {tot_net:+.2f}")
    print(f"  Sample size caveat: N={n}; CI is wide; results are NOT statistically conclusive without N>=120 sessions")

    by_strat: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for t in trades:
        by_strat[t["strategy"]].append(t)
    print("  Per-Strategy Breakdown:")
    for sname, strades in sorted(by_strat.items()):
        sn = len(strades)
        sw = sum(1 for t in strades if t["net"] > 0)
        s_r = sum(t["net_R"] for t in strades) / sn
        s_gross = sum(t["gross"] for t in strades)
        s_fees = sum(t["fees"] for t in strades)
        s_net = sum(t["net"] for t in strades)
        s_gw = sum(t["net"] for t in strades if t["net"] > 0)
        s_gl = abs(sum(t["net"] for t in strades if t["net"] <= 0))
        s_pf = (s_gw / s_gl) if s_gl > 0 else float("inf")
        ex_counts = defaultdict(int)
        for t in strades:
            ex_counts[t["reason"]] += 1
        print(
            f"    {sname:20s} | N={sn:2d} | WR={sw/sn*100:5.1f}% | Exp={s_r:+.3f}R | PF={s_pf:5.2f} | "
            f"Gross={s_gross:+8.2f} | Fees={s_fees:7.2f} | Net={s_net:+8.2f} | Exits={dict(ex_counts)}"
        )


def print_rejection_audit(all_sessions: list[dict[str, Any]], label: str) -> None:
    """Item 7: Print per-strategy top rejection reasons with counts (strategy-generated signals only)."""
    combined_reject: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    combined_lr: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for res in all_sessions:
        for strat, reasons in res.get("rejections", {}).items():
            for r in reasons:
                combined_reject[strat][r] += 1
        for strat, reasons in res.get("per_strategy_last_reject", {}).items():
            for r in reasons:
                combined_lr[strat][r] += 1

    print(f"\n=== REJECTION AUDIT: {label} ===")
    all_strats = ["momentum", "mean_reversion", "vwap_pullback", "donchian_breakout", "squeeze_breakout"]
    for strat in all_strats:
        rg_rejects = dict(sorted(combined_reject[strat].items(), key=lambda x: -x[1]))
        strat_rejects = dict(sorted(combined_lr[strat].items(), key=lambda x: -x[1]))
        print(f"  {strat}:")
        if rg_rejects:
            print(f"    RiskGuard rejections: {rg_rejects}")
        if strat_rejects:
            print(f"    Strategy last_reject: {strat_rejects}")
        if not rg_rejects and not strat_rejects:
            print(f"    (no rejections recorded)")


def run_item8_momentum_gate_comparison(
    equity: float, daily_loss_limit: float, equity_floor: float, baseline_trades: list[dict[str, Any]] | None = None
) -> None:
    """
    Item 8 / C2: Run all 6 sessions with MOMENTUM_BUY_REGIME_GATE=False then True.
    Print BUY vs SELL counts, win rates, expectancy + 95% CI, and full trade ledgers.
    """
    print("\n=== ITEM 8 / C2: MOMENTUM BUY REGIME GATE COMPARISON ===")
    for gate_on in (False, True):
        gate_label = "GATE=ON (BUY requires BULLISH_TREND)" if gate_on else "GATE=OFF (default, no BUY regime filter)"
        all_trades: list[dict[str, Any]] = []
        total_buy = 0
        total_sell = 0
        for dt in SESSION_DATES:
            res = run_session(dt, equity=equity, daily_loss_limit=daily_loss_limit, equity_floor=equity_floor, buy_regime_gate=gate_on)
            if res:
                all_trades.extend(res["trades"])
                total_buy += res["buy_count"]
                total_sell += res["sell_count"]
        n = len(all_trades)
        buy_trades = [t for t in all_trades if t["side"] == "BUY"]
        sell_trades = [t for t in all_trades if t["side"] == "SELL"]

        def _stats_ci(ts: list[dict[str, Any]]) -> str:
            if not ts:
                return "N=0"
            m = len(ts)
            wr = sum(1 for t in ts if t["net"] > 0) / m * 100
            rs = [t["net_R"] for t in ts]
            exp = sum(rs) / m
            std = math.sqrt(sum((r - exp) ** 2 for r in rs) / max(1, m - 1)) if m > 1 else 0.0
            se = std / math.sqrt(m)
            t_crit = 1.96 if m >= 30 else 2.13
            return f"N={m} WR={wr:.1f}% Exp={exp:+.3f}R 95%CI=[{exp - t_crit * se:+.3f}R, {exp + t_crit * se:+.3f}R]"

        print(f"\n  {gate_label}")
        print(f"    Fills: BUY={total_buy} SELL={total_sell} Total={n}")
        print(f"    BUY trades:  {_stats_ci(buy_trades)}")
        print(f"    SELL trades: {_stats_ci(sell_trades)}")
        print(f"    Overall:     {_stats_ci(all_trades)}")
        if not gate_on and baseline_trades is not None:
            b_sig = [(t["symbol"], t["entry_bar_ts"], t["side"], t["entry_px"], t["exit_px"], t["reason"], t["net_R"]) for t in baseline_trades]
            g_sig = [(t["symbol"], t["entry_bar_ts"], t["side"], t["entry_px"], t["exit_px"], t["reason"], t["net_R"]) for t in all_trades]
            print(f"    Determinism check vs Item 6 25k baseline: IDENTICAL={b_sig == g_sig} (N_base={len(b_sig)}, N_gate_off={len(g_sig)})")
        print(f"    --- Ledger ({gate_label}) ---")
        for t in all_trades:
            print(
                f"      {t['symbol']:10s} | {t['entry_bar_ts'].strftime('%Y-%m-%d %H:%M')} | {t['side']:4s} | "
                f"ent={t['entry_px']:8.2f} -> ext={t['exit_px']:8.2f} ({t['reason']:9s}) | {t['net_R']:+.3f}R"
            )


def main() -> None:
    redis_pw = os.environ.get("REDIS_PASSWORD", "")
    test_redis_url = f"redis://:{redis_pw}@redis:6379/1"
    test_db_url = "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test"
    os.environ["DATABASE_URL"] = test_db_url
    os.environ["REDIS_DB"] = "1"
    enforce_test_environment(custom_db_url=test_db_url, custom_redis_url=test_redis_url)
    applied = sync_core_settings()

    print("=" * 70)
    print("Phase 4i Replay — Risk-rule-enforced (Items 5-8 / C1-C5)")
    print(f"Core settings synced: {applied}")
    print("MAX_OPEN=3, MAX_DAILY=6, sector_budget=3%, entry_cutoff=15:00, squareoff=15:20")
    print("=" * 70)

    baseline_25k_trades: list[dict[str, Any]] = []
    for label, eq, dll, floor in [
        ("10k (limits dll=1000 floor=8000)", 10_000.0, 1_000.0, 8_000.0),
        ("25k (limits dll=2500 floor=20000)", 25_000.0, 2_500.0, 20_000.0),
    ]:
        print(f"\n{'='*70}\n  {label}\n{'='*70}")
        all_trades: list[dict[str, Any]] = []
        all_sessions: list[dict[str, Any]] = []
        max_dds: list[float] = []
        cost_samples_printed = False

        for dt in SESSION_DATES:
            res = run_session(dt, equity=eq, max_cost_r=0.25, daily_loss_limit=dll, equity_floor=floor, buy_regime_gate=False)
            if res is None:
                print(f"  {dt}: NO DATA")
                continue
            all_sessions.append(res)
            all_trades.extend(res["trades"])
            max_dds.append(res["max_dd_mtm_pct"])

            if not cost_samples_printed and res["cost_gate_samples"]:
                print(f"  --- C4 Cost-Gate Samples ({label}) ---")
                for s in res["cost_gate_samples"]:
                    print(f"    {s}")
                cost_samples_printed = True

            rg_total = sum(len(v) for v in res["rejections"].values())
            ex_counts = defaultdict(int)
            for t in res["trades"]:
                ex_counts[t["reason"]] += 1
            s_gross = sum(t["gross"] for t in res["trades"])
            s_fees = sum(t["fees"] for t in res["trades"])
            s_net = sum(t["net"] for t in res["trades"])
            s_mean_r = (sum(t["net_R"] for t in res["trades"]) / len(res["trades"])) if res["trades"] else 0.0
            print(
                f"  {dt}: cycles={res['cycles']} fee_pass={res['fee_pass']}/{res['fee_evals']} "
                f"props={res['props']} strat_props={res['per_strategy_props']} fills={len(res['trades'])} "
                f"BUY={res['buy_count']} SELL={res['sell_count']} exits={dict(ex_counts)} rg_rej={rg_total} "
                f"gross={s_gross:+.2f} fees={s_fees:.2f} net={s_net:+.2f} meanR={s_mean_r:+.3f}R "
                f"maxDD_real={res['max_dd_pct']:.2f}% maxDD_mtm={res['max_dd_mtm_pct']:.2f}% "
                f"freeze_fired={res['freeze_fired']}({res['freeze_time']})"
            )
            if dt == "2026-11-09" and eq == 25_000.0:
                print("    --- C3 2026-11-09 25k Trade Ledger ---")
                for t in res["trades"]:
                    print(
                        f"      {t['symbol']:10s} | {t['strategy']:15s} | {t['side']:4s} | qty={t['qty']:4d} | "
                        f"ent={t['entry_bar_ts'].strftime('%H:%M')}@{t['entry_px']:.2f} | "
                        f"ext={t['exit_bar_ts'].strftime('%H:%M')}@{t['exit_px']:.2f} ({t['reason']}) | "
                        f"gross={t['gross']:+.2f} fees={t['fees']:.2f} net={t['net']:+.2f} ({t['net_R']:+.3f}R)"
                    )
                print(f"    --- C3 2026-11-09 25k Realized-PnL Timeline: {res['realized_timeline']}")

        if eq == 25_000.0:
            baseline_25k_trades = list(all_trades)
        summarize_trades(all_trades, label)
        print_rejection_audit(all_sessions, label)
        if max_dds:
            print(f"\n  Worst intraday MTM DD across sessions: {max(max_dds):.2f}%")

    # Item 8 / C2
    run_item8_momentum_gate_comparison(
        equity=25_000.0, daily_loss_limit=2_500.0, equity_floor=20_000.0, baseline_trades=baseline_25k_trades
    )

    print("\n[DONE] Phase 4i replay complete.")


if __name__ == "__main__":
    main()
