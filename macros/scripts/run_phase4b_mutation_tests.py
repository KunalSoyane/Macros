#!/usr/bin/env python3
"""
run_phase4b_mutation_tests.py — Phase 4b Item 1: Real-source file mutation testing.

Mutates REAL source files on disk (3 mutant types each), runs pytest against
each mutant, verifies failure, then restores the original. Computes mutation score.

Mutation types per invariant:
  A) Comparison operator flip (<= -> <, >= -> >, == -> !=)
  B) Constant mutation (threshold shifted)
  C) Removed check (guard clause bypassed / condition False)

Usage:
    python macros/scripts/run_phase4b_mutation_tests.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

MACROS_DIR = Path(__file__).resolve().parent.parent  # macros/
PROJECT_DIR = MACROS_DIR.parent                       # project root
TEST_FILE = "macros/tests/test_phase4_audit_invariants.py"
ENV_PYTHON = {**os.environ, "PYTHONPATH": str(MACROS_DIR)}


@dataclass
class MutantResult:
    invariant: str
    mutant_id: str
    mutant_type: str  # comparison, constant, removed_check
    target_file: str
    description: str
    killed: bool  # True if test FAILED on mutant (good)
    return_code: int
    stdout_snippet: str
    error: Optional[str] = None


@dataclass
class MutationSuite:
    results: list[MutantResult] = field(default_factory=list)

    def add(self, r: MutantResult) -> None:
        self.results.append(r)

    def score(self) -> tuple[int, int, float]:
        killed = sum(1 for r in self.results if r.killed)
        total = len(self.results)
        pct = (killed / total * 100) if total else 0.0
        return killed, total, pct


def backup_and_mutate(filepath: Path, original: str, mutated: str) -> bool:
    text = filepath.read_text(encoding="utf-8")
    if original not in text:
        return False
    filepath.write_text(text.replace(original, mutated, 1), encoding="utf-8")
    return True


def restore(filepath: Path, backup_text: str) -> None:
    filepath.write_text(backup_text, encoding="utf-8")


def run_test(test_id: str) -> tuple[int, str]:
    cmd = [sys.executable, "-m", "pytest", TEST_FILE, "-k", test_id, "--no-cov", "-q", "--no-header", "--tb=no"]
    result = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_DIR), env=ENV_PYTHON)
    combined = (result.stdout + result.stderr)[-2000:]
    return result.returncode, combined


def mutate_and_test(suite: MutationSuite, invariant: str, mutant_id: str, mutant_type: str,
                    filepath: Path, original: str, mutated: str, description: str, test_filter: str) -> None:
    backup = filepath.read_text(encoding="utf-8")
    ok = backup_and_mutate(filepath, original, mutated)
    if not ok:
        suite.add(MutantResult(
            invariant=invariant, mutant_id=mutant_id, mutant_type=mutant_type,
            target_file=str(filepath.relative_to(PROJECT_DIR)),
            description=description, killed=False, return_code=-1,
            stdout_snippet="", error="Pattern not found in source file"
        ))
        print(f"  [{mutant_id}] {description} ... ERROR (Pattern not found)")
        return

    print(f"  [{mutant_id}] {description} ... ", end="", flush=True)
    rc, out = run_test(test_filter)
    killed = rc != 0  # test FAILED = mutant killed
    restore(filepath, backup)

    suite.add(MutantResult(
        invariant=invariant, mutant_id=mutant_id, mutant_type=mutant_type,
        target_file=str(filepath.relative_to(PROJECT_DIR)),
        description=description, killed=killed, return_code=rc,
        stdout_snippet=out[-300:]
    ))
    print("KILLED ✓" if killed else "SURVIVED ✗")


def define_mutations(suite: MutationSuite) -> None:
    ks_file = MACROS_DIR / "risk_guard" / "killswitch.py"
    caps_file = MACROS_DIR / "risk_guard" / "caps.py"
    guard_file = MACROS_DIR / "risk_guard" / "guard.py"
    pm_file = MACROS_DIR / "exec" / "position_manager.py"
    bf_file = MACROS_DIR / "exec" / "broker_factory.py"
    upstox_file = MACROS_DIR / "exec" / "upstox_broker.py"

    # ── INV-1: DAILY_LOSS_LIMIT_INR (killswitch.py) ─────────────────────────
    mutate_and_test(suite, "INV-1", "1A", "comparison",
        ks_file,
        "if current_daily_pnl <= -abs(self.daily_loss_limit):",
        "if current_daily_pnl < -abs(self.daily_loss_limit):",
        "INV-1 comparison: <= -> < (boundary -1000 not triggered)",
        "test_invariant_1")

    mutate_and_test(suite, "INV-1", "1B", "constant",
        ks_file,
        "self.daily_loss_limit = (\n            daily_loss_limit if daily_loss_limit is not None else float(settings.DAILY_LOSS_LIMIT_INR)\n        )",
        "self.daily_loss_limit = 50000.0",
        "INV-1 constant: daily_loss_limit 1000 -> 50000",
        "test_invariant_1")

    mutate_and_test(suite, "INV-1", "1C", "removed_check",
        ks_file,
        "if current_equity <= self.equity_floor:",
        "if False:  # mutant: equity_floor check disabled",
        "INV-1 removed: equity_floor check bypassed",
        "test_invariant_1")

    # ── INV-2: MAX_OPEN_POSITIONS & CAPS (caps.py) ──────────────────────────
    mutate_and_test(suite, "INV-2", "2A", "comparison",
        caps_file,
        "if current_open_count >= self.max_open_positions:",
        "if current_open_count > self.max_open_positions:",
        "INV-2 comparison: >= -> > (allows 3 open positions)",
        "test_invariant_2")

    mutate_and_test(suite, "INV-2", "2B", "constant",
        caps_file,
        "self.max_open_positions = max_open_positions or settings.MAX_OPEN_POSITIONS",
        "self.max_open_positions = 100",
        "INV-2 constant: max_open_positions 3 -> 100",
        "test_invariant_2")

    mutate_and_test(suite, "INV-2", "2C", "removed_check",
        caps_file,
        "if current_open_count >= self.max_open_positions:\n            raise CapBreachError(",
        "if False:  # mutant\n            raise CapBreachError(",
        "INV-2 removed: open positions cap check disabled",
        "test_invariant_2")

    # ── INV-3: ENTRY_CUTOFF (guard.py) ──────────────────────────────────────
    mutate_and_test(suite, "INV-3", "3A", "comparison",
        guard_file,
        "if check_time >= cutoff_time:",
        "if check_time > cutoff_time:",
        "INV-3 comparison: >= -> > (15:00 cutoff boundary allowed)",
        "test_invariant_3")

    mutate_and_test(suite, "INV-3", "3B", "constant",
        guard_file,
        'cutoff_time = dt_time(ch, cm)',
        'cutoff_time = dt_time(23, 59)',
        "INV-3 constant: cutoff_time 15:00 -> 23:59",
        "test_invariant_3")

    mutate_and_test(suite, "INV-3", "3C", "removed_check",
        guard_file,
        "if check_time >= cutoff_time:\n                reason = f\"Entry rejected: Past intraday entry cutoff",
        "if False:  # mutant\n                reason = f\"Entry rejected: Past intraday entry cutoff",
        "INV-3 removed: entry cutoff rejection bypassed",
        "test_invariant_3")

    # ── INV-4: KILL-SWITCH KEYS (killswitch.py) ─────────────────────────────
    mutate_and_test(suite, "INV-4", "4A", "comparison",
        ks_file,
        'for key in KILL_SWITCH_KEYS:',
        'for key in ("macros:unknown_key",):',
        "INV-4 comparison: keys filtered to single unknown key",
        "test_invariant_4")

    mutate_and_test(suite, "INV-4", "4B", "constant",
        ks_file,
        'KILL_SWITCH_KEYS = (',
        'KILL_SWITCH_KEYS = ("non_existent_key",) or (',
        "INV-4 constant: KILL_SWITCH_KEYS replaced with non-existent key",
        "test_invariant_4")

    mutate_and_test(suite, "INV-4", "4C", "removed_check",
        ks_file,
        "if val:\n                val_str",
        "if False:\n                val_str",
        "INV-4 removed: killswitch key detection bypassed",
        "test_invariant_4")

    # ── INV-5: STALE QUOTE & SANITY (position_manager.py) ───────────────────
    mutate_and_test(suite, "INV-5", "5A", "comparison",
        pm_file,
        "is_stale = (src_ts is None) or ((now_ts - src_ts) > max_age)",
        "is_stale = (src_ts is None) or ((now_ts - src_ts) > max_age * 1000)",
        "INV-5 comparison: max_age multiplied by 1000 in stale check",
        "test_invariant_5")

    mutate_and_test(suite, "INV-5", "5B", "constant",
        pm_file,
        'max_age = getattr(settings, "ACTIVE_QUOTE_MAX_AGE_SEC", 60)',
        'max_age = 999999',
        "INV-5 constant: max_age 60 -> 999999",
        "test_invariant_5")

    mutate_and_test(suite, "INV-5", "5C", "removed_check",
        pm_file,
        "is_stale = (src_ts is None) or ((now_ts - src_ts) > max_age)",
        "is_stale = False  # mutant",
        "INV-5 removed: is_stale check forced to False",
        "test_invariant_5")

    # ── INV-6: ORDER FAILURE & RETRIES (upstox_broker.py) ───────────────────
    mutate_and_test(suite, "INV-6", "6A", "comparison",
        upstox_file,
        'if resp.status_code != 200 or resp_json.get("status") != "success":',
        'if resp.status_code == 200 and resp_json.get("status") != "success":',
        "INV-6 comparison: != 200 inverted to == 200",
        "test_invariant_6")

    mutate_and_test(suite, "INV-6", "6B", "constant",
        upstox_file,
        'if resp.status_code != 200',
        'if resp.status_code != 999',
        "INV-6 constant: status_code check 200 -> 999",
        "test_invariant_6")

    mutate_and_test(suite, "INV-6", "6C", "removed_check",
        upstox_file,
        'if resp.status_code != 200 or resp_json.get("status") != "success":\n            err_details =',
        'if False:\n            err_details =',
        "INV-6 removed: order error detection bypassed",
        "test_invariant_6")

    # ── INV-7: RESTART RECOVERY (position_manager.py) ───────────────────────
    mutate_and_test(suite, "INV-7", "7A", "comparison",
        pm_file,
        "stmt = select(Position).where(Position.is_open == True)",
        "stmt = select(Position).where(Position.is_open == False)",
        "INV-7 comparison: is_open == True inverted to False",
        "test_invariant_7")

    mutate_and_test(suite, "INV-7", "7B", "constant",
        pm_file,
        'Position.is_open == True',
        'Position.is_open == None',
        "INV-7 constant: True replaced with None",
        "test_invariant_7")

    mutate_and_test(suite, "INV-7", "7C", "removed_check",
        pm_file,
        "positions_db = session.scalars(stmt).all()",
        "positions_db = []  # mutant",
        "INV-7 removed: positions query returns empty list",
        "test_invariant_7")

    # ── INV-8: MONITORED SL (position_manager.py) ───────────────────────────
    mutate_and_test(suite, "INV-8", "8A", "comparison",
        pm_file,
        "elif is_long and (low_price <= sl or live_price <= sl):",
        "elif is_long and (low_price < sl and live_price < sl):",
        "INV-8 comparison: <= sl inverted to < sl (boundary not triggered)",
        "test_invariant_8")

    mutate_and_test(suite, "INV-8", "8B", "constant",
        pm_file,
        'hit_reason = "🛑 STOP LOSS HIT"',
        'hit_reason = "🛑 SL TRIGGERED"',
        "INV-8 constant: STOP LOSS HIT message changed",
        "test_invariant_8")

    mutate_and_test(suite, "INV-8", "8C", "removed_check",
        pm_file,
        'elif is_long and (low_price <= sl or live_price <= sl):\n                    hit_reason = "🛑 STOP LOSS HIT"',
        'elif False:\n                    hit_reason = "🛑 STOP LOSS HIT"',
        "INV-8 removed: long STOP LOSS HIT check disabled",
        "test_invariant_8")

    # ── INV-9: IP MISMATCH (broker_factory.py) ──────────────────────────────
    mutate_and_test(suite, "INV-9", "9A", "comparison",
        bf_file,
        'if redis_client.exists("macros:freeze:ip_mismatch"):',
        'if not redis_client.exists("macros:freeze:ip_mismatch"):',
        "INV-9 comparison: exists inverted to not exists",
        "test_invariant_9")

    mutate_and_test(suite, "INV-9", "9B", "constant",
        bf_file,
        'reasons.append("IP mismatch freeze flag active in Redis")',
        'reasons.append("Different error flag active in Redis")',
        "INV-9 constant: error reason string modified",
        "test_invariant_9")

    mutate_and_test(suite, "INV-9", "9C", "removed_check",
        bf_file,
        'if redis_client.exists("macros:freeze:ip_mismatch"):\n                reasons.append("IP mismatch freeze flag active in Redis")',
        'if False:\n                reasons.append("IP mismatch freeze flag active in Redis")',
        "INV-9 removed: IP mismatch check bypassed",
        "test_invariant_9")

    # ── INV-10: EXIT RETRY BACKOFF & ALERT (position_manager.py) ────────────
    mutate_and_test(suite, "INV-10", "10A", "comparison",
        pm_file,
        "if is_retriable and attempt < max_retries - 1:",
        "if is_retriable and attempt <= 0:",
        "INV-10 comparison: attempt < max_retries - 1 reduced to <= 0 (max 1 retry)",
        "test_invariant_10")

    mutate_and_test(suite, "INV-10", "10B", "constant",
        pm_file,
        'wait_time = (attempt + 1) * 2',
        'wait_time = 0',
        "INV-10 constant: backoff sleep wait_time set to 0",
        "test_invariant_10")

    mutate_and_test(suite, "INV-10", "10C", "removed_check",
        pm_file,
        "self.alerter.send_alert(",
        "# mutant\n                    pass # self.alerter.send_alert(",
        "INV-10 removed: retry alert disabled",
        "test_invariant_10")

    # ── INV-11: DAILY TRADES CAP (caps.py) ──────────────────────────────────
    mutate_and_test(suite, "INV-11", "11A", "comparison",
        caps_file,
        "if current_daily_trades >= self.max_daily_trades:",
        "if current_daily_trades > self.max_daily_trades:",
        "INV-11 comparison: >= -> > (allows 6 daily trades)",
        "test_invariant_2")

    mutate_and_test(suite, "INV-11", "11B", "constant",
        caps_file,
        'else getattr(settings, "MAX_TRADES_PER_DAY", 6)',
        'else 999',
        "INV-11 constant: max_daily_trades fallback set to 999",
        "test_invariant_2")

    mutate_and_test(suite, "INV-11", "11C", "removed_check",
        caps_file,
        "if current_daily_trades >= self.max_daily_trades:\n            raise CapBreachError(",
        "if False:\n            raise CapBreachError(",
        "INV-11 removed: max daily trades check bypassed",
        "test_invariant_2")

    # ── INV-12: SECTOR RISK BUDGET (caps.py) ─────────────────────────────────
    mutate_and_test(suite, "INV-12", "12A", "comparison",
        caps_file,
        "if total_sector_risk > max_sector_risk:",
        "if total_sector_risk > max_sector_risk * 100:",
        "INV-12 comparison: max_sector_risk threshold scaled by 100",
        "test_invariant_2")

    mutate_and_test(suite, "INV-12", "12B", "constant",
        caps_file,
        "self.max_sector_risk_pct = max_sector_risk_pct or settings.SECTOR_RISK_BUDGET_PCT",
        "self.max_sector_risk_pct = 99.0",
        "INV-12 constant: sector_risk_budget_pct set to 99%",
        "test_invariant_2")

    mutate_and_test(suite, "INV-12", "12C", "removed_check",
        caps_file,
        "if total_sector_risk > max_sector_risk:\n            raise CapBreachError(",
        "if False:\n            raise CapBreachError(",
        "INV-12 removed: sector risk budget check bypassed",
        "test_invariant_2")

    # ── INV-13: PROPOSAL VALIDATION & TIME CUTOFF (guard.py) ────────────────
    mutate_and_test(suite, "INV-13", "13A", "comparison",
        guard_file,
        "if check_time >= cutoff_time:",
        "if check_time > cutoff_time:",
        "INV-13 comparison: check_time >= cutoff_time inverted",
        "test_invariant_3")

    mutate_and_test(suite, "INV-13", "13B", "constant",
        guard_file,
        'cutoff_time = dt_time(ch, cm)',
        'cutoff_time = dt_time(23, 59)',
        "INV-13 constant: cutoff_time 15:00 -> 23:59",
        "test_invariant_3")

    mutate_and_test(suite, "INV-13", "13C", "removed_check",
        guard_file,
        "if check_time >= cutoff_time:\n                reason =",
        "if False:\n                reason =",
        "INV-13 removed: cutoff time early return bypassed",
        "test_invariant_3")

    # ── INV-14: KILL SWITCH CHECK IN GUARD (guard.py) ───────────────────────
    mutate_and_test(suite, "INV-14", "14A", "comparison",
        guard_file,
        "if frozen and not is_exit:",
        "if not frozen and not is_exit:",
        "INV-14 comparison: frozen flag check inverted",
        "test_invariant_4")

    mutate_and_test(suite, "INV-14", "14B", "constant",
        guard_file,
        'verdict="REJECTED"',
        'verdict="APPROVED"',
        "INV-14 constant: frozen verdict set to APPROVED",
        "test_invariant_4")

    mutate_and_test(suite, "INV-14", "14C", "removed_check",
        guard_file,
        "if frozen and not is_exit:\n            reason = f\"Entry rejected: Trading frozen ({freeze_reason})\"",
        "if False:\n            reason = f\"Entry rejected: Trading frozen ({freeze_reason})\"",
        "INV-14 removed: frozen trading check bypassed",
        "test_invariant_4")

    # ── INV-15: BROKER IDEMPOTENCY LOOKUP (position_manager.py) ──────────────
    mutate_and_test(suite, "INV-15", "15A", "comparison",
        pm_file,
        'if idemp_res and idemp_res.get("accepted"):',
        'if idemp_res and not idemp_res.get("accepted"):',
        "INV-15 comparison: accepted status inverted",
        "test_invariant_12")

    mutate_and_test(suite, "INV-15", "15B", "constant",
        pm_file,
        'return True, "Broker exit order already accepted", float(idemp_res.get("fill_price", exit_price))',
        'return False, "Failed", 0.0',
        "INV-15 constant: idempotency return marked False",
        "test_invariant_12")

    mutate_and_test(suite, "INV-15", "15C", "removed_check",
        pm_file,
        'if hasattr(self.broker, "check_exit_order_idempotency"):',
        'if False:  # mutant',
        "INV-15 removed: idempotency check call bypassed",
        "test_invariant_12")

    # ── INV-16: STALE QUOTE ACTION DISPATCH (position_manager.py) ────────────
    mutate_and_test(suite, "INV-16", "16A", "comparison",
        pm_file,
        'if stale_action in ("EXIT_MARKET", "EXIT_AT_MARKET"):',
        'if stale_action not in ("EXIT_MARKET", "EXIT_AT_MARKET"):',
        "INV-16 comparison: stale exit action condition inverted",
        "test_invariant_13")

    mutate_and_test(suite, "INV-16", "16B", "constant",
        pm_file,
        'reason="EMERGENCY_STALE_QUOTE_EXIT"',
        'reason="NORMAL_EXIT"',
        "INV-16 constant: stale quote exit reason tag changed",
        "test_invariant_13")

    mutate_and_test(suite, "INV-16", "16C", "removed_check",
        pm_file,
        'if stale_action in ("EXIT_MARKET", "EXIT_AT_MARKET"):\n                            log.error(',
        'if False:\n                            log.error(',
        "INV-16 removed: stale quote emergency exit bypassed",
        "test_invariant_13")

    # ── INV-17: KILLSWITCH ACTION MONITOR VS FLATTEN (position_manager.py) ───
    mutate_and_test(suite, "INV-17", "17A", "comparison",
        pm_file,
        'if redis_killswitch_active and ks_action == "MONITOR":',
        'if redis_killswitch_active and ks_action != "MONITOR":',
        "INV-17 comparison: ks_action == MONITOR inverted",
        "test_invariant_14")

    mutate_and_test(suite, "INV-17", "17B", "removed_check",
        pm_file,
        'if redis_killswitch_active and ks_action == "MONITOR":',
        'if False:  # mutant',
        "INV-17 removed: MONITOR policy check bypassed",
        "test_invariant_14")


def main() -> None:
    print("=" * 80)
    print("PHASE 4b ITEM 1 — REAL SOURCE FILE MUTATION TESTING")
    print("=" * 80)

    suite = MutationSuite()
    define_mutations(suite)

    killed, total, pct = suite.score()

    print()
    print("=" * 80)
    print(f"FINAL MUTATION SCORE: {killed}/{total} killed ({pct:.1f}%)")
    print("=" * 80)
    print()

    print(f"{'Mutant':<8} {'Inv':<8} {'Type':<18} {'Status':<10} {'Target File'}")
    print("-" * 80)
    for r in suite.results:
        killed_str = "KILLED ✓" if r.killed else "SURVIVED ✗"
        fname = Path(r.target_file).name
        print(f"{r.mutant_id:<8} {r.invariant:<8} {r.mutant_type:<18} {killed_str:<10} {fname}")
        if r.error:
            print(f"         ERROR: {r.error}")

    out_file = Path("/tmp/phase4b_mutation_results.json")
    try:
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(json.dumps({
            "score": {"killed": killed, "total": total, "pct": pct},
            "results": [
                {k: v for k, v in vars(r).items()}
                for r in suite.results
            ]
        }, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nResults saved to {out_file}")
    except Exception as e:
        print(f"Could not save to /tmp: {e}")


if __name__ == "__main__":
    main()
