"""
scripts/run_phase4i_mutants.py — Phase 4i Item 13:
45 targeted domain mutants across:
  1. risk_guard/guard.py (9 mutants)
  2. risk_guard/killswitch.py (9 mutants)
  3. exec/position_manager.py (9 mutants)
  4. exec/paper_broker.py (9 mutants)
  5. risk_guard/caps.py (9 mutants)
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MUTANTS: list[dict] = [
    # ── 1. risk_guard/guard.py (9) ───────────────────────────────────────────
    {
        "id": "G1",
        "file": "risk_guard/guard.py",
        "desc": "Bypass killswitch freeze check (if False and not is_exit)",
        "old": "if frozen and not is_exit:",
        "new": "if False and not is_exit:",
        "tests": ["tests/test_phase0_safety.py", "tests/test_phase4_audit_invariants.py"],
    },
    {
        "id": "G2",
        "file": "risk_guard/guard.py",
        "desc": "Allow synthetic data source in non-dev mode",
        "old": 'if _env != "dev" and prop_source == "synthetic":',
        "new": 'if _env == "NEVER" and prop_source == "synthetic":',
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase_a_data_integrity.py", "-k", "synthetic"],
    },
    {
        "id": "G3",
        "file": "risk_guard/guard.py",
        "desc": "Flip entry cutoff >= to > (allows exact 15:00)",
        "old": "if check_time >= cutoff_time:",
        "new": "if check_time > cutoff_time:",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_cutoffs.py"],
    },
    {
        "id": "G4",
        "file": "risk_guard/guard.py",
        "desc": "Disable entry cutoff check (not is_exit -> False)",
        "old": 'if not is_exit and segment != "CRYPTO":',
        "new": 'if False and segment != "CRYPTO":',
        "tests": ["tests/test_cutoffs.py"],
    },
    {
        "id": "G5",
        "file": "risk_guard/guard.py",
        "desc": "Bypass per-symbol open/pending guard",
        "old": "if has_open or has_pending:",
        "new": "if False:",
        "tests": ["tests/test_phase4e_paper_positions.py"],
    },
    {
        "id": "G6",
        "file": "risk_guard/guard.py",
        "desc": "Invert per-symbol guard (has_open and has_pending)",
        "old": "if has_open or has_pending:",
        "new": "if has_open and has_pending:",
        "tests": ["tests/test_phase4e_paper_positions.py"],
    },
    {
        "id": "G7",
        "file": "risk_guard/guard.py",
        "desc": "Bypass open positions cap check",
        "old": "self.caps.check_open_positions_limit(current_open_positions)",
        "new": "pass # self.caps.check_open_positions_limit(current_open_positions)",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py", "tests/test_phase4e_paper_positions.py"],
    },
    {
        "id": "G8",
        "file": "risk_guard/guard.py",
        "desc": "Bypass account exposure check",
        "old": "self.caps.check_account_exposure(",
        "new": "if False: self.caps.check_account_exposure(",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_account_exposure.py"],
    },
    {
        "id": "G9",
        "file": "risk_guard/guard.py",
        "desc": "Bypass daily trades limit check",
        "old": "self.caps.check_daily_trades_limit(current_daily_trades)",
        "new": "pass # self.caps.check_daily_trades_limit(current_daily_trades)",
        "tests": ["tests/test_phase4_audit_invariants.py"],
    },
    # ── 2. risk_guard/killswitch.py (9) ──────────────────────────────────────
    {
        "id": "K1",
        "file": "risk_guard/killswitch.py",
        "desc": "Daily loss threshold <= changed to < (misses exact limit)",
        "old": "if current_daily_pnl <= -abs(self.daily_loss_limit):",
        "new": "if current_daily_pnl < -abs(self.daily_loss_limit):",
        "tests": ["tests/test_phase0_safety.py", "tests/test_phase4_audit_invariants.py"],
    },
    {
        "id": "K2",
        "file": "risk_guard/killswitch.py",
        "desc": "Daily loss sign inverted (+abs instead of -abs)",
        "old": "if current_daily_pnl <= -abs(self.daily_loss_limit):",
        "new": "if current_daily_pnl <= abs(self.daily_loss_limit):",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
    {
        "id": "K3",
        "file": "risk_guard/killswitch.py",
        "desc": "Equity floor threshold <= changed to < (misses exact floor)",
        "old": "if current_equity <= self.equity_floor:",
        "new": "if current_equity < self.equity_floor:",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py", "tests/test_phase4_audit_invariants.py"],
    },
    {
        "id": "K4",
        "file": "risk_guard/killswitch.py",
        "desc": "Equity floor check disabled (False)",
        "old": "if current_equity <= self.equity_floor:",
        "new": "if False:",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
    {
        "id": "K5",
        "file": "risk_guard/killswitch.py",
        "desc": "is_frozen() always returns False",
        "old": "return True, f\"{key}={val_str}\"",
        "new": "return False, None",
        "tests": ["tests/test_phase0_safety.py", "tests/test_phase4_audit_invariants.py"],
    },
    {
        "id": "K6",
        "file": "risk_guard/killswitch.py",
        "desc": "trigger_freeze skips setting Redis key",
        "old": "self.r.set(KILLSWITCH_REDIS_KEY, reason)",
        "new": "pass # self.r.set(KILLSWITCH_REDIS_KEY, reason)",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
    {
        "id": "K7",
        "file": "risk_guard/killswitch.py",
        "desc": "clear_freeze skips deleting Redis key",
        "old": "self.r.delete(KILLSWITCH_REDIS_KEY)",
        "new": "pass # self.r.delete(KILLSWITCH_REDIS_KEY)",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
    {
        "id": "K8",
        "file": "risk_guard/killswitch.py",
        "desc": "evaluate_state skips is_frozen() fallback",
        "old": "return self.is_frozen()",
        "new": "return False, None",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
    {
        "id": "K9",
        "file": "risk_guard/killswitch.py",
        "desc": "KILLSWITCH_REDIS_KEY mutated",
        "old": 'KILLSWITCH_REDIS_KEY = "macros:freeze:kill_switch"',
        "new": 'KILLSWITCH_REDIS_KEY = "macros:freeze:wrong_key"',
        "tests": ["tests/test_phase0_safety.py", "tests/test_phase4_audit_invariants.py"],
    },
    # ── 3. exec/position_manager.py (9) ──────────────────────────────────────
    {
        "id": "M1",
        "file": "exec/position_manager.py",
        "desc": "Skip writing exec heartbeat to Redis",
        "old": 'self.r.set("macros:heartbeat:exec", str(int(time.time())), ex=300)',
        "new": "pass # heartbeat skipped",
        "tests": ["tests/test_phase4e_heartbeat.py"],
    },
    {
        "id": "M2",
        "file": "exec/position_manager.py",
        "desc": "Idle cutoff >= changed to >",
        "old": "if now_ist.time() >= cutoff_time and not positions:",
        "new": "if now_ist.time() > cutoff_time and not positions:",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_cutoffs.py"],
    },
    {
        "id": "M3",
        "file": "exec/position_manager.py",
        "desc": "Squareoff >= changed to >",
        "old": "is_eod_panic = now_ist.time() >= sq_time",
        "new": "is_eod_panic = now_ist.time() > sq_time",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_cutoffs.py"],
    },
    {
        "id": "M4",
        "file": "exec/position_manager.py",
        "desc": "KILLSWITCH_ACTION MONITOR forces panic flatten",
        "old": 'if redis_killswitch_active and ks_action == "MONITOR":',
        "new": 'if redis_killswitch_active and ks_action == "NEVER":',
        "tests": ["tests/test_phase4_audit_invariants.py"],
    },
    {
        "id": "M5",
        "file": "exec/position_manager.py",
        "desc": "Disable zombie cleanup check",
        "old": 'if opened_date != today_date and product == "MIS" and segment == "EQUITY":',
        "new": "if False:",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_position_manager_live.py"],
    },
    {
        "id": "M6",
        "file": "exec/position_manager.py",
        "desc": "Market hours open 9:15 changed to 9:30",
        "old": "market_open = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)",
        "new": "market_open = now_ist.replace(hour=9, minute=30, second=0, microsecond=0)",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase4e_heartbeat.py"],
    },
    {
        "id": "M7",
        "file": "exec/position_manager.py",
        "desc": "Query closed positions instead of open positions",
        "old": "stmt = select(Position).where(Position.is_open == True)",
        "new": "stmt = select(Position).where(Position.is_open == False)",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase4e_paper_positions.py", "tests/test_position_manager_live.py"],
    },
    {
        "id": "M8",
        "file": "exec/position_manager.py",
        "desc": "Bypass shutdown.flag check in scan_open_positions",
        "old": "if os.path.exists(SHUTDOWN_FLAG):",
        "new": "if False:",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_position_manager_live.py"],
    },
    {
        "id": "M9",
        "file": "exec/position_manager.py",
        "desc": "Heartbeat TTL lowered from 300 to 1",
        "old": 'self.r.set("macros:heartbeat:exec", str(int(time.time())), ex=300)',
        "new": 'self.r.set("macros:heartbeat:exec", str(int(time.time())), ex=1)',
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase4e_heartbeat.py"],
    },
    # ── 4. exec/paper_broker.py (9) ──────────────────────────────────────────
    {
        "id": "P1",
        "file": "exec/paper_broker.py",
        "desc": "Bypass HMAC signature verification",
        "old": "verify_order_signature(signed_order)",
        "new": "pass # verify_order_signature(signed_order)",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py", "tests/test_phase2_safety.py"],
    },
    {
        "id": "P2",
        "file": "exec/paper_broker.py",
        "desc": "Invert BUY slippage direction (1 - slippage)",
        "old": "fill_price = round(price * (1.0 + self.slippage_pct), 2)",
        "new": "fill_price = round(price * (1.0 - self.slippage_pct), 2)",
        "tests": ["tests/test_phase_b_execution_risk.py", "tests/test_phase2_safety.py"],
    },
    {
        "id": "P3",
        "file": "exec/paper_broker.py",
        "desc": "Invert SELL slippage direction (1 + slippage)",
        "old": "fill_price = round(price * (1.0 - self.slippage_pct), 2)",
        "new": "fill_price = round(price * (1.0 + self.slippage_pct), 2)",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase_b_execution_risk.py", "tests/test_phase2_safety.py"],
    },
    {
        "id": "P4",
        "file": "exec/paper_broker.py",
        "desc": "Disable B1 SL/TP re-anchoring to fill price",
        "old": 'if signed_order.get("sl") is not None and signed_order.get("tp") is not None:',
        "new": "if False:",
        "tests": ["tests/test_phase_b_execution_risk.py"],
    },
    {
        "id": "P5",
        "file": "exec/paper_broker.py",
        "desc": "Zero out transaction fees",
        "old": "fee = calculate_single_leg_fee(turnover, side, product=product, segment=segment)",
        "new": "fee = 0.0",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase2_safety.py"],
    },
    {
        "id": "P6",
        "file": "exec/paper_broker.py",
        "desc": "Set pos.is_open = False on new LONG open",
        "old": "pos.is_open = True",
        "new": "pos.is_open = False",
        "tests": ["tests/test_phase4e_paper_positions.py"],
    },
    {
        "id": "P7",
        "file": "exec/paper_broker.py",
        "desc": "Bypass compliance product_side gate",
        "old": "_compliance.validate_product_side(side, product)",
        "new": "pass # _compliance.validate_product_side(side, product)",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase2_safety.py"],
    },
    {
        "id": "P8",
        "file": "exec/paper_broker.py",
        "desc": "Bypass compliance leverage gate",
        "old": "_compliance.validate_leverage(leverage, segment)",
        "new": "pass # _compliance.validate_leverage(leverage, segment)",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase2_safety.py"],
    },
    {
        "id": "P9",
        "file": "exec/paper_broker.py",
        "desc": "Do not subtract fee from gross_pnl in net_pnl",
        "old": "net_pnl = round(gross_pnl - fee, 2)",
        "new": "net_pnl = round(gross_pnl, 2)",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase2_safety.py", "tests/test_phase4e_paper_positions.py"],
    },
    # ── 5. risk_guard/caps.py (9) ────────────────────────────────────────────
    {
        "id": "C1",
        "file": "risk_guard/caps.py",
        "desc": "Open positions >= changed to > (allows 4 when max=3)",
        "old": "if current_open_count >= self.max_open_positions:",
        "new": "if current_open_count > self.max_open_positions:",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
    {
        "id": "C2",
        "file": "risk_guard/caps.py",
        "desc": "Daily trades >= changed to > (allows 7 when max=6)",
        "old": "if current_daily_trades >= self.max_daily_trades:",
        "new": "if current_daily_trades > self.max_daily_trades:",
        "tests": ["tests/test_phase4_audit_invariants.py"],
    },
    {
        "id": "C3",
        "file": "risk_guard/caps.py",
        "desc": "Sector risk > changed to >=",
        "old": "if total_sector_risk > max_sector_risk:",
        "new": "if total_sector_risk >= max_sector_risk:",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
    {
        "id": "C4",
        "file": "risk_guard/caps.py",
        "desc": "Sector risk check disabled",
        "old": "if total_sector_risk > max_sector_risk:",
        "new": "if False:",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
    {
        "id": "C5",
        "file": "risk_guard/caps.py",
        "desc": "Leverage limit > changed to False",
        "old": "if leverage > allowed_leverage:",
        "new": "if False:",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
    {
        "id": "C6",
        "file": "risk_guard/caps.py",
        "desc": "Account margin constraint > changed to False",
        "old": "if total_margin > equity:",
        "new": "if False:",
        "tests": ["tests/test_account_exposure.py"],
    },
    {
        "id": "C7",
        "file": "risk_guard/caps.py",
        "desc": "Account gross leverage > changed to False",
        "old": "if total_notional > max_gross_notional:",
        "new": "if False:",
        "tests": ["tests/test_account_exposure.py"],
    },
    {
        "id": "C8",
        "file": "risk_guard/caps.py",
        "desc": "CNC allowed leverage changed from 1.0 to 5.0",
        "old": 'self.max_leverage if (segment.upper() == "CRYPTO" or product.upper() == "MIS") else 1.0',
        "new": 'self.max_leverage if (segment.upper() == "CRYPTO" or product.upper() == "MIS") else 5.0',
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
    {
        "id": "C9",
        "file": "risk_guard/caps.py",
        "desc": "Trade risk calculation ignores abs()",
        "old": "risk_per_share = abs(price - sl)",
        "new": "risk_per_share = price - sl",
        "tests": ["tests/test_phase4i_mutant_killers.py", "tests/test_phase0_safety.py"],
    },
]


def main() -> None:
    # Pre-validate all patterns exist
    for m in MUTANTS:
        p = ROOT / m["file"]
        text = p.read_text(encoding="utf-8")
        cnt = text.count(m["old"])
        if cnt == 0:
            raise RuntimeError(f"Mutant {m['id']} target not found in {m['file']}: {m['old']!r}")

    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT)

    results = []
    by_file: dict[str, dict[str, int]] = {}

    for m in MUTANTS:
        p = ROOT / m["file"]
        orig = p.read_text(encoding="utf-8")
        mutated = orig.replace(m["old"], m["new"], 1)
        by_file.setdefault(m["file"], {"killed": 0, "survived": 0})
        try:
            p.write_text(mutated, encoding="utf-8")
            cmd = [sys.executable, "-m", "pytest", *m["tests"], "--no-cov", "-q", "-x"]
            try:
                proc = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=60)
                killed = proc.returncode != 0
            except subprocess.TimeoutExpired:
                killed = True  # timeout treated as killed (infinite loop / hang)
        finally:
            p.write_text(orig, encoding="utf-8")

        status = "KILLED" if killed else "SURVIVED"
        by_file[m["file"]]["killed" if killed else "survived"] += 1
        results.append((m["id"], m["file"], status, m["desc"]))
        print(f"  [{m['id']}] {m['file']:25s} | {status:8s} | {m['desc']}", flush=True)

    total = len(results)
    killed_tot = sum(1 for r in results if r[2] == "KILLED")
    survived_tot = total - killed_tot
    score = (killed_tot / total) * 100.0 if total else 0.0
    print(f"\n=== MUTATION SUMMARY: {killed_tot}/{total} KILLED ({score:.1f}%), {survived_tot} SURVIVED ===")
    for f, counts in by_file.items():
        ftot = counts["killed"] + counts["survived"]
        print(f"  {f:26s}: {counts['killed']}/{ftot} killed ({counts['killed']/ftot*100:.1f}%)")


if __name__ == "__main__":
    main()