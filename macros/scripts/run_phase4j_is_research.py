"""
scripts/run_phase4j_is_research.py — Phase 4j Phase 1: In-Sample (IS) Strategy & Stop-Design Research.

Runs strictly on the 84 In-Sample (IS) sessions (2026-05-04..2026-08-31) in macros_test + Redis db=1.
OOS sessions (2026-09-01..2026-11-25) are NEVER touched here.
"""
from __future__ import annotations

import os
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros_test")
os.environ.setdefault("REDIS_URL", "redis://redis:6379/1")
os.environ.setdefault("REDIS_DB", "1")
os.environ.setdefault("MACROS_ENV", "paper")
os.environ.setdefault("LIVE_TRADING_ARMED", "false")
os.environ.setdefault("LIVE_PHASE_L_CONFIRMED", "false")

from core.data.audit_guard import enforce_test_environment
from core.data.resampler import resample_1m_to_timeframe
from core.analysis.indicators import compute_snapshot
from core.analysis.regime import RegimeClassifier
from core.analysis.screener import check_fee_viability
from core.strategies.momentum import MomentumStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.vwap_pullback import VWAPPullbackStrategy
from core.strategies.donchian_breakout import DonchianBreakoutStrategy
from core.strategies.squeeze_breakout import SqueezeBreakoutStrategy
from core.strategies.breakout import BreakoutStrategy
from exec.fees import calculate_round_trip_fees
from scripts.run_phase4i_replay import (
    IST,
    SLIPPAGE_PCT,
    ReplayRiskGuard,
    build_daily_ohlc,
    check_bar_exit,
    sync_core_settings,
)
from scripts.run_phase4i_part4_walkforward import (
    DAILY_LOSS_LIMIT,
    EQUITY_FLOOR,
    EQUITY_SYMBOLS,
    STARTING_EQUITY,
    _apply_stop_variant,
    get_clean_session_dates_sql,
    load_oos_1m_candles,
    summarize_oos,
)


def precompute_session_fast(date_str: str, all_candles: dict[str, list[Any]]) -> dict[str, Any]:
    d_obj = datetime.strptime(date_str, "%Y-%m-%d").date()
    warmup_start = datetime(d_obj.year, d_obj.month, d_obj.day, 0, 0, tzinfo=IST) - timedelta(days=25)
    session_end = datetime(d_obj.year, d_obj.month, d_obj.day, 23, 59, tzinfo=IST)

    candles_by_sym: dict[str, list[Any]] = {}
    bars_5m_by_sym: dict[str, list[Any]] = {}
    bars_1m_today_by_5m: dict[str, dict[datetime, list[Any]]] = defaultdict(lambda: defaultdict(list))

    for sym, c_list in all_candles.items():
        sub = [c for c in c_list if warmup_start <= c.ts <= session_end]
        if not sub:
            continue
        candles_by_sym[sym] = sub
        bars_5m_by_sym[sym] = resample_1m_to_timeframe(sub, timeframe="5m", exclude_in_progress=False)
        for c in sub:
            c_ist = c.ts.astimezone(IST)
            if c_ist.date() == d_obj:
                bucket_min = (c_ist.minute // 5) * 5
                b_ts = c_ist.replace(minute=bucket_min, second=0, microsecond=0)
                bars_1m_today_by_5m[sym][b_ts].append(c)

    daily_ohlc = build_daily_ohlc(candles_by_sym, date_str)
    clf = RegimeClassifier()

    start_dt = datetime.strptime(f"{date_str} 09:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    end_dt = datetime.strptime(f"{date_str} 15:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)

    snaps_by_t: dict[datetime, list[tuple[str, Any, Any]]] = defaultdict(list)
    sym_idx: dict[str, int] = {sym: 0 for sym in EQUITY_SYMBOLS}
    cur_t = start_dt
    while cur_t <= end_dt:
        for sym in EQUITY_SYMBOLS:
            all_5m = bars_5m_by_sym.get(sym, [])
            idx = sym_idx[sym]
            while idx < len(all_5m) and all_5m[idx].ts < cur_t:
                idx += 1
            sym_idx[sym] = idx
            if idx < 51:
                continue
            bars_5m = all_5m[max(0, idx - 150):idx]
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
                snaps_by_t[cur_t].append((sym, snap, reg))
            except Exception:
                continue
        cur_t += timedelta(minutes=5)

    return {
        "date": date_str,
        "d_obj": d_obj,
        "candles_by_sym": candles_by_sym,
        "bars_1m_today_by_5m": bars_1m_today_by_5m,
        "snaps_by_t": snaps_by_t,
    }


def run_is_variant(sess_data: dict[str, Any], cfg_v: dict[str, Any]) -> dict[str, Any]:
    date_str = sess_data["date"]
    d_obj = sess_data["d_obj"]
    candles_by_sym = sess_data["candles_by_sym"]
    bars_1m_today_by_5m = sess_data["bars_1m_today_by_5m"]
    snaps_by_t = sess_data["snaps_by_t"]

    guard = ReplayRiskGuard(equity=STARTING_EQUITY, daily_loss_limit=DAILY_LOSS_LIMIT, equity_floor=EQUITY_FLOOR)

    strategies = []
    if cfg_v.get("use_momentum", True):
        strategies.append(
            MomentumStrategy(
                equity=STARTING_EQUITY,
                atr_sl_mult=cfg_v.get("mom_sl_mult", 1.5),
                atr_tp_mult=cfg_v.get("mom_tp_mult", 3.0),
            )
        )
    if cfg_v.get("use_vwap", True):
        strategies.append(
            VWAPPullbackStrategy(
                equity=STARTING_EQUITY,
                daily_atr_min_pct=cfg_v.get("daily_atr_min_pct", 2.0),
                adx_min=cfg_v.get("adx_min", 25.0),
            )
        )
    if cfg_v.get("use_mean_rev", True):
        strategies.append(
            MeanReversionStrategy(
                equity=STARTING_EQUITY,
                adx_max=cfg_v.get("mr_adx_max", 20.0),
                z_thresh=cfg_v.get("mr_z_thresh", 2.0),
                rsi_low=cfg_v.get("mr_rsi_low", 10.0),
                rsi_high=cfg_v.get("mr_rsi_high", 90.0),
            )
        )
    if cfg_v.get("use_squeeze", True):
        strategies.append(
            SqueezeBreakoutStrategy(
                equity=STARTING_EQUITY,
                daily_atr_min_pct=cfg_v.get("daily_atr_min_pct", 2.0),
                adx_min=cfg_v.get("adx_min", 25.0),
            )
        )
    if cfg_v.get("use_donchian", True):
        strategies.append(
            DonchianBreakoutStrategy(
                equity=STARTING_EQUITY,
                daily_atr_min_pct=cfg_v.get("daily_atr_min_pct", 2.0),
                adx_min=cfg_v.get("adx_min", 25.0),
            )
        )
    if cfg_v.get("use_breakout", False):
        strategies.append(
            BreakoutStrategy(
                equity=STARTING_EQUITY,
                volume_ratio_min=cfg_v.get("brk_vol_min", 1.5),
            )
        )

    import config as _cfg_mod
    try:
        object.__setattr__(_cfg_mod.settings, "MOMENTUM_BUY_REGIME_GATE", cfg_v.get("buy_regime_gate", False))
    except Exception:
        pass

    closed_trades: list[dict[str, Any]] = []
    mtm_equity_curve = [STARTING_EQUITY]

    start_dt = datetime.strptime(f"{date_str} 09:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    end_dt = datetime.strptime(f"{date_str} 15:00:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    sq_dt = datetime.strptime(f"{date_str} 15:20:00", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    stop_variant = cfg_v.get("stop_variant", "baseline_0.40pct")
    max_entry_hm = cfg_v.get("max_entry_hm", "15:00")
    min_adx_mom = cfg_v.get("mom_min_adx", 0.0)
    anti_chase = cfg_v.get("mom_anti_chase", False)
    min_vol_mom = cfg_v.get("mom_min_vol", 0.0)

    def _record_mtm(bar_start: datetime) -> None:
        unr = 0.0
        for s_open, pos in guard.open_positions.items():
            b_list = bars_1m_today_by_5m[s_open].get(bar_start)
            if b_list:
                mark = float(b_list[-1].close)
                unr += (mark - pos["entry"]) * pos["qty"] if pos["side"] == "BUY" else (pos["entry"] - mark) * pos["qty"]
        mtm_equity_curve.append(guard.cur_equity + unr)

    def _close_pos(sym: str, pos: dict[str, Any], exit_px: float, exit_ts: datetime, reason: str) -> None:
        qty = pos["qty"]
        entry_px = pos["entry"]
        side = pos["side"]
        gross = (exit_px - entry_px) * qty if side == "BUY" else (entry_px - exit_px) * qty
        fees = calculate_round_trip_fees(entry_px * qty, exit_px * qty, side, product="equity_intraday", segment="EQUITY").total_fee
        net = gross - fees
        risk_1r = max(0.01, abs(entry_px - pos["sl"]) * qty)
        tr = {
            "date": date_str,
            "symbol": sym,
            "strategy": pos["strategy"],
            "side": side,
            "qty": qty,
            "entry_bar_ts": pos["entry_bar_ts"],
            "entry_px": entry_px,
            "sl": pos["sl"],
            "tp": pos["tp"],
            "exit_bar_ts": exit_ts,
            "exit_px": exit_px,
            "reason": reason,
            "gross": round(gross, 2),
            "fees": round(fees, 2),
            "net": round(net, 2),
            "risk_1r": round(risk_1r, 2),
            "net_R": round(net / risk_1r, 4),
            "fee_R": round(fees / risk_1r, 4),
            "regime": pos["regime"],
            "atr_pct": pos["atr_pct"],
            "stop_pct": pos["stop_pct"],
            "tp_pct": pos["tp_pct"],
        }
        guard.record_exit(sym, tr["net"])
        closed_trades.append(tr)
        for strat in strategies:
            strat.equity = guard.cur_equity
        if guard.daily_pnl <= -DAILY_LOSS_LIMIT or guard.cur_equity <= EQUITY_FLOOR:
            guard._frozen = True

    def _process_exits(bar_start: datetime) -> None:
        for sym in list(guard.open_positions.keys()):
            pos = guard.open_positions[sym]
            bars_now = bars_1m_today_by_5m[sym].get(bar_start, [])
            if not bars_now:
                continue
            bar_hi = max(c.high for c in bars_now)
            bar_lo = min(c.low for c in bars_now)
            hit = check_bar_exit(pos["side"], pos["sl"], pos["tp"], bar_lo, bar_hi)
            if hit is not None:
                reason, exit_px = hit
                _close_pos(sym, pos, exit_px, bar_start, reason)
        _record_mtm(bar_start)

    cur_t = start_dt
    while cur_t <= end_dt:
        if cur_t.strftime("%H:%M") <= max_entry_hm:
            cycle_proposals = []
            for sym, snap, reg in snaps_by_t.get(cur_t, []):
                viab = check_fee_viability(
                    price=snap.last_close,
                    atr=snap.atr_14,
                    equity=guard.cur_equity,
                    max_cost_r=0.25,
                    product="equity_intraday",
                )
                if not viab.viable:
                    continue
                for strat in strategies:
                    strat.equity = guard.cur_equity
                    if strat.name == "breakout":
                        strat.set_volume_context(snap.volume_ratio_20, 1.0)
                    prop = strat.generate(sym, snap, reg)
                    if prop is None:
                        continue
                    if strat.name == "mean_reversion" and cfg_v.get("mr_trend_aligned", False):
                        if reg.regime_label == "BULLISH_TREND" and prop.side != "BUY":
                            continue
                        if reg.regime_label == "BEARISH_TREND" and prop.side != "SELL":
                            continue
                    if strat.name == "momentum":
                        if min_adx_mom > 0 and (snap.adx_14 is None or snap.adx_14 < min_adx_mom):
                            continue
                        if min_vol_mom > 0 and snap.volume_ratio_20 < min_vol_mom:
                            continue
                        if anti_chase:
                            if abs(snap.last_close - snap.vwap) / max(1e-6, snap.atr_14) > 2.5:
                                continue
                            if prop.side == "BUY" and snap.rsi_14 > 70.0:
                                continue
                            if prop.side == "SELL" and snap.rsi_14 < 30.0:
                                continue
                    cycle_proposals.append((prop, viab.size_result.qty, snap, reg.regime_label))

            cycle_proposals.sort(key=lambda x: x[0].confidence, reverse=True)
            for prop, qty, snap, reg_val in cycle_proposals[:2]:
                sym = prop.symbol
                next_bars = bars_1m_today_by_5m[sym].get(cur_t, [])
                if not next_bars:
                    continue
                next_open = float(next_bars[0].open)
                side_u = prop.side.upper()

                if stop_variant == "baseline_0.40pct":
                    ent_p, sl_p, tp_p, q_p = prop.entry_price, prop.sl, prop.tp, qty
                else:
                    v_res = _apply_stop_variant(side_u, prop.entry_price, prop.sl, prop.tp, prop.entry_price, snap.atr_14, stop_variant)
                    if v_res is None:
                        continue
                    sl_p, tp_p, q_ovr = v_res
                    ent_p = prop.entry_price
                    q_p = q_ovr if q_ovr is not None else qty

                approved = guard.try_entry(
                    sym=sym, strategy=prop.strategy, side=prop.side,
                    qty=q_p, price=ent_p, sl=sl_p, tp=tp_p, cur_t=cur_t,
                )
                if not approved or guard.last_signed_order is None:
                    continue

                fill_px, sl, tp, approved_qty = guard.execute_paper_fill(guard.last_signed_order, next_open)
                pos = {
                    "strategy": prop.strategy,
                    "side": side_u,
                    "qty": approved_qty,
                    "signal_ts": cur_t,
                    "entry_bar_ts": cur_t,
                    "entry": fill_px,
                    "sl": sl,
                    "tp": tp,
                    "regime": reg_val,
                    "atr_pct": round(snap.atr_14 / max(0.01, fill_px), 6),
                    "stop_pct": round(abs(fill_px - sl) / max(0.01, fill_px), 6),
                    "tp_pct": round(abs(tp - fill_px) / max(0.01, fill_px), 6),
                }
                guard.record_fill(sym, pos)

                bar_hi = max(c.high for c in next_bars)
                bar_lo = min(c.low for c in next_bars)
                hit = check_bar_exit(side_u, sl, tp, bar_lo, bar_hi)
                if hit is not None:
                    reason, exit_px = hit
                    _close_pos(sym, guard.open_positions[sym], exit_px, cur_t, reason)

        if cur_t > start_dt:
            _process_exits(cur_t)
        cur_t += timedelta(minutes=5)

    bar_t = end_dt + timedelta(minutes=5)
    while bar_t < sq_dt:
        _process_exits(bar_t)
        bar_t += timedelta(minutes=5)

    for sym in list(guard.open_positions.keys()):
        pos = guard.open_positions[sym]
        bars_sq = bars_1m_today_by_5m[sym].get(sq_dt, [])
        sq_open = float(bars_sq[0].open) if bars_sq else pos["entry"]
        exit_px = round(sq_open * (1.0 - SLIPPAGE_PCT if pos["side"] == "BUY" else 1.0 + SLIPPAGE_PCT), 2)
        _close_pos(sym, pos, exit_px, sq_dt, "SQUAREOFF_1520")

    pk = mtm_equity_curve[0]
    mdd = 0.0
    for v in mtm_equity_curve:
        if v > pk:
            pk = v
        dd = (pk - v) / pk if pk > 0 else 0.0
        if dd > mdd:
            mdd = dd

    return {"date": date_str, "trades": closed_trades, "max_dd_mtm": mdd}


def main() -> None:
    t0 = time.time()
    enforce_test_environment()
    sync_core_settings()

    clean_dates = get_clean_session_dates_sql()
    split_idx = int(len(clean_dates) * 0.60)
    is_dates = clean_dates[:split_idx]
    print(f"Phase 4j IS Research: {len(is_dates)} IS sessions ({is_dates[0]}..{is_dates[-1]})", flush=True)

    if "--oos-frozen" in sys.argv:
        import core.strategies.mean_reversion as mr_mod
        from scripts.run_phase4i_part4_walkforward import run_permutation_baseline

        oos_dates = clean_dates[split_idx:]
        print(f"Phase 4j Frozen OOS Validation (MR1): {len(oos_dates)} OOS sessions ({oos_dates[0]}..{oos_dates[-1]})", flush=True)
        oos_warmup = (datetime.strptime(oos_dates[0], "%Y-%m-%d") - timedelta(days=28)).strftime("%Y-%m-%d")
        oos_c = load_oos_1m_candles(oos_warmup)
        pre_oos = [precompute_session_fast(d, oos_c) for d in oos_dates]
        mr_mod._ALLOWED_REGIMES = frozenset({"CHOPPY_RANGE", "LOW_VOL"})
        cfg_v = {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 25.0, "mr_z_thresh": 1.5, "mr_rsi_low": 20.0, "mr_rsi_high": 80.0}
        if "--oos-variant" in sys.argv:
            v_name = sys.argv[sys.argv.index("--oos-variant") + 1]
            if v_name == "MR_CHOP_Z12_R25":
                cfg_v.update({"mr_adx_max": 25.0, "mr_z_thresh": 1.2, "mr_rsi_low": 25.0, "mr_rsi_high": 75.0})
            elif v_name == "MR_CHOP_Z10_R30":
                cfg_v.update({"mr_adx_max": 28.0, "mr_z_thresh": 1.0, "mr_rsi_low": 30.0, "mr_rsi_high": 70.0})
            elif v_name == "MR_ALL_TREND_ALIGNED":
                mr_mod._ALLOWED_REGIMES = frozenset({"CHOPPY_RANGE", "LOW_VOL", "BULLISH_TREND", "BEARISH_TREND"})
                cfg_v.update({"mr_adx_max": 30.0, "mr_z_thresh": 1.5, "mr_rsi_low": 20.0, "mr_rsi_high": 80.0, "mr_trend_aligned": True})
            elif v_name == "VWAP_FLOOR60":
                cfg_v = {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_mean_rev": False, "use_vwap": True, "use_squeeze": False, "use_donchian": False, "daily_atr_min_pct": 1.0, "adx_min": 25.0, "max_entry_hm": "13:30"}
        trades, mdd = [], 0.0
        for sd in pre_oos:
            res = run_is_variant(sd, cfg_v)
            trades.extend(res["trades"])
            mdd = max(mdd, res["max_dd_mtm"])
        s = summarize_oos(trades, mdd)
        print(
            f"FROZEN OOS (MR1): N={s['N']} WR={s['WR']:.1f}% Exp={s['exp_R']:+.3f}R "
            f"95%CI=[{s['ci'][0]:+.3f}R, {s['ci'][1]:+.3f}R] CI_excl_0={s['ci_excludes_0']} "
            f"PF={s['PF']:.2f} fee_R={s['fee_R']:.3f}R Net={s['net']:+.2f} maxDD={s['max_dd']:.2f}%",
            flush=True,
        )
        if trades:
            perm = run_permutation_baseline(trades, oos_c, n_shuffles=1000, seed=42)
            print(
                f"PERM: perm_mean={perm['perm_mean_R']:+.3f}R [p5={perm['perm_p5']:+.3f}R, p95={perm['perm_p95']:+.3f}R] "
                f"obs={perm['obs_exp_R']:+.3f}R p_value={perm['p_value']:.4f}",
                flush=True,
            )
        return

    warmup_dt = (datetime.strptime(is_dates[0], "%Y-%m-%d") - timedelta(days=28)).strftime("%Y-%m-%d")
    all_candles = load_oos_1m_candles(warmup_dt)
    # Trim candles after is_dates[-1] so OOS data is strictly untouched
    is_end_dt = datetime.strptime(f"{is_dates[-1]} 23:59:59", "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    is_candles = {s: [c for c in v if c.ts <= is_end_dt] for s, v in all_candles.items()}
    print(f"Loaded IS candles: {sum(len(v) for v in is_candles.values())} rows", flush=True)

    t_pre = time.time()
    precomputed_is = []
    for i_d, d in enumerate(is_dates, 1):
        precomputed_is.append(precompute_session_fast(d, is_candles))
        if i_d % 15 == 0 or i_d == len(is_dates):
            print(f"  Precomputed {i_d}/{len(is_dates)} IS sessions ({time.time() - t_pre:.1f}s)", flush=True)

    if "--mr-sweep" in sys.argv:
        import core.strategies.mean_reversion as mr_mod
        sweeps = [
            ("MR1_choppy_adx25_z1.5_r20", {"CHOPPY_RANGE", "LOW_VOL"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 25.0, "mr_z_thresh": 1.5, "mr_rsi_low": 20.0, "mr_rsi_high": 80.0}),
            ("MR2_choppy_adx28_z1.5_r25", {"CHOPPY_RANGE", "LOW_VOL"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 28.0, "mr_z_thresh": 1.5, "mr_rsi_low": 25.0, "mr_rsi_high": 75.0}),
            ("MR3_choppy_adx30_z1.2_r30", {"CHOPPY_RANGE", "LOW_VOL"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 30.0, "mr_z_thresh": 1.2, "mr_rsi_low": 30.0, "mr_rsi_high": 70.0}),
            ("MR4_allreg_adx25_z1.5_r25", {"CHOPPY_RANGE", "LOW_VOL", "BULLISH_TREND", "BEARISH_TREND"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 25.0, "mr_z_thresh": 1.5, "mr_rsi_low": 25.0, "mr_rsi_high": 75.0}),
            ("MR5_allreg_adx25_z1.8_r20", {"CHOPPY_RANGE", "LOW_VOL", "BULLISH_TREND", "BEARISH_TREND"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 25.0, "mr_z_thresh": 1.8, "mr_rsi_low": 20.0, "mr_rsi_high": 80.0}),
            ("MR6_allreg_adx30_z1.5_r25", {"CHOPPY_RANGE", "LOW_VOL", "BULLISH_TREND", "BEARISH_TREND"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 30.0, "mr_z_thresh": 1.5, "mr_rsi_low": 25.0, "mr_rsi_high": 75.0}),
        ]
        print("\n=== PHASE 1b: MEAN REVERSION IS SWEEP (84 SESSIONS, 25k PROFILE) ===", flush=True)
        for name, regs, cfg_v in sweeps:
            mr_mod._ALLOWED_REGIMES = frozenset(regs)
            trades, mdd = [], 0.0
            for sd in precomputed_is:
                r = run_is_variant(sd, cfg_v)
                trades.extend(r["trades"])
                mdd = max(mdd, r["max_dd_mtm"])
            s = summarize_oos(trades, mdd)
            print(
                f"  {name:<26} | N={s['N']:3d} | WR={s['WR']:5.1f}% | Exp={s['exp_R']:+.3f}R | "
                f"95%CI=[{s['ci'][0]:+.3f}R, {s['ci'][1]:+.3f}R] | PF={s['PF']:5.2f} | "
                f"fee_R={s['fee_R']:.3f}R | Net={s['net']:+9.2f} | maxDD={s['max_dd']:5.2f}%",
                flush=True,
            )
        print(f"\nCompleted MR sweep in {time.time() - t0:.1f}s", flush=True)
        return

    if "--edge-sweep" in sys.argv:
        import core.strategies.mean_reversion as mr_mod
        edge_sweeps = [
            ("MR_CHOP_Z15_R20", {"CHOPPY_RANGE", "LOW_VOL"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 25.0, "mr_z_thresh": 1.5, "mr_rsi_low": 20.0, "mr_rsi_high": 80.0}),
            ("MR_CHOP_Z12_R25", {"CHOPPY_RANGE", "LOW_VOL"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 25.0, "mr_z_thresh": 1.2, "mr_rsi_low": 25.0, "mr_rsi_high": 75.0}),
            ("MR_CHOP_Z10_R30", {"CHOPPY_RANGE", "LOW_VOL"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 28.0, "mr_z_thresh": 1.0, "mr_rsi_low": 30.0, "mr_rsi_high": 70.0}),
            ("MR_ALL_TREND_ALIGNED", {"CHOPPY_RANGE", "LOW_VOL", "BULLISH_TREND", "BEARISH_TREND"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 30.0, "mr_z_thresh": 1.5, "mr_rsi_low": 20.0, "mr_rsi_high": 80.0, "mr_trend_aligned": True}),
            ("VWAP_FLOOR60_1330", {"CHOPPY_RANGE", "LOW_VOL"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_mean_rev": False, "use_vwap": True, "use_squeeze": False, "use_donchian": False, "daily_atr_min_pct": 1.0, "adx_min": 25.0, "max_entry_hm": "13:30"}),
            ("DONCH_FLOOR60_1330", {"CHOPPY_RANGE", "LOW_VOL"}, {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_mean_rev": False, "use_vwap": False, "use_squeeze": False, "use_donchian": True, "daily_atr_min_pct": 1.0, "adx_min": 25.0, "max_entry_hm": "13:30"}),
        ]
        print("\n=== PHASE 1c: IS EDGE & FREQUENCY SWEEP (84 SESSIONS, 25k PROFILE) ===", flush=True)
        for name, regs, cfg_v in edge_sweeps:
            mr_mod._ALLOWED_REGIMES = frozenset(regs)
            trades, mdd = [], 0.0
            for sd in precomputed_is:
                r = run_is_variant(sd, cfg_v)
                trades.extend(r["trades"])
                mdd = max(mdd, r["max_dd_mtm"])
            s = summarize_oos(trades, mdd)
            print(
                f"  {name:<22} | N={s['N']:3d} | WR={s['WR']:5.1f}% | Exp={s['exp_R']:+.3f}R | "
                f"95%CI=[{s['ci'][0]:+.3f}R, {s['ci'][1]:+.3f}R] | PF={s['PF']:5.2f} | "
                f"fee_R={s['fee_R']:.3f}R | Net={s['net']:+9.2f} | maxDD={s['max_dd']:5.2f}%",
                flush=True,
            )
        print(f"\nCompleted edge sweep in {time.time() - t0:.1f}s", flush=True)
        return

    variants = {
        "V0_baseline": {},
        "V1_floor_0.60pct": {"stop_variant": "floor_0.60pct"},
        "V2_mom_adx_reg": {"stop_variant": "floor_0.60pct", "buy_regime_gate": True, "mom_min_adx": 22.0, "max_entry_hm": "13:30"},
        "V3_mom_anti_chase": {"stop_variant": "floor_0.60pct", "buy_regime_gate": True, "mom_min_adx": 22.0, "max_entry_hm": "13:30", "mom_anti_chase": True, "mom_min_vol": 1.2},
        "V4_diversified_only": {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_breakout": True, "daily_atr_min_pct": 1.0, "adx_min": 20.0, "mr_adx_max": 25.0, "mr_z_thresh": 1.5, "mr_rsi_low": 20.0, "mr_rsi_high": 80.0, "brk_vol_min": 1.3},
        "V5_div_plus_mom": {"stop_variant": "floor_0.60pct", "buy_regime_gate": True, "mom_min_adx": 22.0, "max_entry_hm": "13:30", "mom_anti_chase": True, "mom_min_vol": 1.2, "use_breakout": True, "daily_atr_min_pct": 1.0, "adx_min": 20.0, "mr_adx_max": 25.0, "mr_z_thresh": 1.5, "mr_rsi_low": 20.0, "mr_rsi_high": 80.0, "brk_vol_min": 1.3},
        "V6_mean_rev_only": {"stop_variant": "floor_0.60pct", "use_momentum": False, "use_vwap": False, "use_squeeze": False, "use_donchian": False, "mr_adx_max": 25.0, "mr_z_thresh": 1.5, "mr_rsi_low": 20.0, "mr_rsi_high": 80.0},
        "V7_wide_atr_2_4": {"stop_variant": "floor_0.60pct", "buy_regime_gate": True, "mom_min_adx": 22.0, "max_entry_hm": "13:30", "mom_anti_chase": True, "mom_sl_mult": 2.0, "mom_tp_mult": 4.0, "daily_atr_min_pct": 1.0, "adx_min": 20.0},
    }

    print("\n=== PHASE 1: IS RESULTS (84 SESSIONS, 25k PROFILE) ===", flush=True)
    for name, cfg_v in variants.items():
        trades = []
        mdd = 0.0
        for sd in precomputed_is:
            r = run_is_variant(sd, cfg_v)
            trades.extend(r["trades"])
            mdd = max(mdd, r["max_dd_mtm"])
        s = summarize_oos(trades, mdd)
        by_s = defaultdict(int)
        for t in trades:
            by_s[t["strategy"]] += 1
        print(
            f"  {name:<20} | N={s['N']:3d} | WR={s['WR']:5.1f}% | Exp={s['exp_R']:+.3f}R | "
            f"95%CI=[{s['ci'][0]:+.3f}R, {s['ci'][1]:+.3f}R] | PF={s['PF']:5.2f} | "
            f"fee_R={s['fee_R']:.3f}R | Net={s['net']:+9.2f} | maxDD={s['max_dd']:5.2f}% | strats={dict(by_s)}",
            flush=True,
        )
    print(f"\nCompleted IS research in {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
