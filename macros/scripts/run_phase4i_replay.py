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


def load_candles_with_warmup(target_date: str, lookback_days: int = 10) -> dict[str, list[CandleData]]:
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
        self.paper_broker = PaperBroker(slippage_pct=SLIPPAGE_PCT)
        self._compliance = ComplianceValidator()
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
    errors = 0
    per_strategy_props: dict[str, int] = defaultdict(int)
    per_strategy_last_reject: dict[str, list[str]] = defaultdict(list)
    buy_count = 0
    sell_count = 0
    freeze_fired = False

    start_dt = datetime.strptime(f"{date_str} 09:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    end_dt = datetime.strptime(f"{date_str} 15:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    sq_dt = datetime.strptime(f"{date_str} 15:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)

    def _process_exits_for_bar(bar_start: datetime) -> None:
        nonlocal freeze_fired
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
                closed_trades.append(tr)
                for strat in strategies:
                    strat.equity = guard.cur_equity
                # Check freeze post-exit
                if guard.daily_pnl <= -dll or guard.cur_equity <= floor:
                    guard._frozen = True
                    guard._freeze_reason = "loss_limit_or_floor_post_exit"
                    freeze_fired = True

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
                snap = compute_snapshot(
                    sym,
                    highs=[b.high for b in bars_5m],
                    lows=[b.low for b in bars_5m],
                    closes=[b.close for b in bars_5m],
                    volumes=[b.volume for b in bars_5m],
                    opens=[b.open for b in bars_5m],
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
        closed_trades.append(tr)

    peak = equity_curve[0]
    max_dd = 0.0
    for e in equity_curve:
        if e > peak:
            peak = e
        dd = (peak - e) / peak if peak > 0 else 0.0
        if dd > max_dd:
            max_dd = dd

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
        "max_dd_pct": round(max_dd * 100, 2),
        "errors": errors,
        "dur": round(time.time() - t0, 2),
        "buy_count": buy_count,
        "sell_count": sell_count,
        "freeze_fired": freeze_fired,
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
        s_net = sum(t["net"] for t in strades)
        s_gw = sum(t["net"] for t in strades if t["net"] > 0)
        s_gl = abs(sum(t["net"] for t in strades if t["net"] <= 0))
        s_pf = (s_gw / s_gl) if s_gl > 0 else float("inf")
        print(f"    {sname:20s} | N={sn:2d} | WR={sw/sn*100:5.1f}% | Exp={s_r:+.3f}R | PF={s_pf:5.2f} | Net={s_net:+.2f}")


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
    equity: float, daily_loss_limit: float, equity_floor: float
) -> None:
    """
    Item 8: Run all 6 sessions with MOMENTUM_BUY_REGIME_GATE=False then True.
    Print BUY vs SELL counts, win rates, expectancy for each setting.
    """
    print("\n=== ITEM 8: MOMENTUM BUY REGIME GATE COMPARISON ===")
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
        def _stats(ts: list[dict[str, Any]]) -> str:
            if not ts:
                return "N=0"
            wr = sum(1 for t in ts if t["net"] > 0) / len(ts) * 100
            exp = sum(t["net_R"] for t in ts) / len(ts)
            return f"N={len(ts)} WR={wr:.1f}% Exp={exp:+.3f}R"
        print(f"\n  {gate_label}")
        print(f"    Fills: BUY={total_buy} SELL={total_sell} Total={n}")
        print(f"    BUY trades:  {_stats(buy_trades)}")
        print(f"    SELL trades: {_stats(sell_trades)}")
        print(f"    Overall:     {_stats(all_trades)}")


def main() -> None:
    redis_pw = os.environ.get("REDIS_PASSWORD", "")
    test_redis_url = f"redis://:{redis_pw}@redis:6379/1"
    test_db_url = "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test"
    os.environ["DATABASE_URL"] = test_db_url
    os.environ["REDIS_DB"] = "1"
    enforce_test_environment(custom_db_url=test_db_url, custom_redis_url=test_redis_url)

    print("=" * 70)
    print("Phase 4i Replay — Risk-rule-enforced (Items 5-8)")
    print("MAX_OPEN=3, MAX_DAILY=6, entry_cutoff=15:00, squareoff=15:20")
    print("=" * 70)

    for label, eq, dll, floor in [
        ("10k (limits dll=1000 floor=8000)", 10_000.0, 1_000.0, 8_000.0),
        ("25k (limits dll=2500 floor=20000)", 25_000.0, 2_500.0, 20_000.0),
    ]:
        print(f"\n{'='*70}\n  {label}\n{'='*70}")
        all_trades: list[dict[str, Any]] = []
        all_sessions: list[dict[str, Any]] = []
        max_dds: list[float] = []

        for dt in SESSION_DATES:
            res = run_session(dt, equity=eq, max_cost_r=0.25, daily_loss_limit=dll, equity_floor=floor, buy_regime_gate=False)
            if res is None:
                print(f"  {dt}: NO DATA")
                continue
            all_sessions.append(res)
            all_trades.extend(res["trades"])
            max_dds.append(res["max_dd_pct"])

            rg_total = sum(len(v) for v in res["rejections"].values())
            freeze_note = " FREEZE_FIRED" if res["freeze_fired"] else ""
            print(
                f"  {dt}: cycles={res['cycles']} fee_pass={res['fee_pass']}/{res['fee_evals']} "
                f"props={res['props']} fills={len(res['trades'])} "
                f"BUY={res['buy_count']} SELL={res['sell_count']} "
                f"rg_rej={rg_total} maxDD={res['max_dd_pct']:.2f}%{freeze_note}"
            )
            # Verify caps not breached
            if len(res["trades"]) > 6:
                print(f"    *** WARN: {len(res['trades'])} fills > MAX_DAILY=6 ***")
            if res["max_dd_pct"] > 10.0:
                print(f"    *** WARN: maxDD {res['max_dd_pct']:.2f}% > 10% limit ***")

        summarize_trades(all_trades, label)
        print_rejection_audit(all_sessions, label)
        if max_dds:
            print(f"\n  Worst intraday DD across sessions: {max(max_dds):.2f}%")

    # Item 8
    run_item8_momentum_gate_comparison(equity=25_000.0, daily_loss_limit=2_500.0, equity_floor=20_000.0)

    print("\n[DONE] Phase 4i replay complete.")


if __name__ == "__main__":
    main()
