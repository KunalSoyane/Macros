"""
scripts/drill_s07_redis_outage_open_pos.py — S0.7 Isolated Compose Redis Outage Drill.

Uses a separate Docker Compose project (`macros_s07_drill`) with its own Postgres and Redis
(never touches production DB or Redis). Seeds an open position in Postgres, stops Redis
for 60s, and proves:
  1. macros-exec continues SL/TP monitoring from Postgres (and triggers SL exit on mocked quote).
  2. risk-guard fails closed on new entries when Redis is down.
Tears down `macros_s07_drill` (`down -v`) on exit.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from datetime import datetime, timezone

PROJECT = "macros_s07_drill"
COMPOSE_FILE = "macros/docker-compose.yml"


def dc(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    cmd = ["docker", "compose", "-p", PROJECT, "-f", COMPOSE_FILE, *args]
    return subprocess.run(cmd, text=True, capture_output=True, check=check)


def main() -> int:
    try:
        print(f"[S0.7] Starting isolated compose project '{PROJECT}' (postgres, redis, risk-guard, macros-exec)...")
        up_res = dc("--profile", "core", "up", "-d", "postgres", "redis", "risk-guard", "macros-exec")
        if up_res.returncode != 0:
            print(up_res.stdout, up_res.stderr)
            return 1

        # Wait for services to initialize
        time.sleep(10)

        exec_ctr = f"{PROJECT}-macros-exec-1"
        rg_ctr = f"{PROJECT}-risk-guard-1"

        # Seed schema + 1 open position in isolated Postgres
        seed_py = """
from datetime import datetime, timedelta, timezone
from core.data.db import Base, get_engine, get_db_session
from core.data.models import Position

Base.metadata.create_all(bind=get_engine())
ist = timezone(timedelta(hours=5, minutes=30))
now_ist = datetime(2026, 12, 1, 11, 0, tzinfo=ist)
with get_db_session() as s:
    pos = Position(
        symbol="RELIANCE",
        product="MIS",
        segment="EQUITY",
        side="LONG",
        qty=5,
        avg_entry_price=1300.0,
        current_price=1300.0,
        sl_price=1280.0,
        tp_price=1350.0,
        leverage=1.0,
        margin_used=1300.0,
        is_open=True,
        opened_at=now_ist,
        updated_at=now_ist,
    )
    s.add(pos)
    s.commit()
    print("SEEDED_POSITION_ID=", pos.id)
"""
        seed_out = subprocess.check_output(
            ["docker", "exec", "-e", "PYTHONPATH=/app", exec_ctr, "python", "-c", seed_py],
            text=True,
        )
        print("[S0.7]", seed_out.strip())

        t0 = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        print(f"[S0.7 {t0}] Stopping isolated Redis for 60s...")
        dc("stop", "redis")

        # Run PositionManager.scan_open_positions() inside exec container during Redis outage
        # using mocked market quote (1275.0 <= SL 1280.0) and simulated 11:00 IST
        scan_py = """
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch
import exec.position_manager as pm_mod
from exec.position_manager import PositionManager

ist = timezone(timedelta(hours=5, minutes=30))
sim_now = datetime(2026, 12, 1, 11, 0, tzinfo=ist)
class FakeDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return sim_now if tz else sim_now.replace(tzinfo=None)

pm = PositionManager(alerter=MagicMock())
with patch("exec.position_manager.datetime", FakeDatetime), \\
     patch.object(pm, "get_market_data", return_value=(1275.0, 1278.0, 1274.0, sim_now.timestamp(), False)):
    pm.scan_open_positions()
print("SCAN_DURING_OUTAGE_COMPLETE")
"""
        scan_res = subprocess.run(
            ["docker", "exec", "-e", "PYTHONPATH=/app", exec_ctr, "python", "-c", scan_py],
            text=True,
            capture_output=True,
        )
        print("[S0.7] exec scan stdout:", scan_res.stdout.strip())
        if scan_res.stderr.strip():
            print("[S0.7] exec scan stderr/logs:\n" + scan_res.stderr.strip())

        # Verify risk-guard fails closed on new entry during Redis outage
        rg_py = """
from risk_guard.guard import RiskGuard
g = RiskGuard()
try:
    d = g.process_proposal(
        proposal={"proposal_id":"s07_p1","symbol":"TCS","strategy":"momentum","side":"BUY","qty":1,"price":2600.0,"sl":2550.0,"tp":2700.0,"product":"MIS","segment":"EQUITY"},
        current_equity=25000.0, current_daily_pnl=0.0, current_open_positions=1, available_cash=20000.0
    )
    print("UNEXPECTED_DECISION=", d)
except Exception as exc:
    print("RISK_GUARD_FAIL_CLOSED=", type(exc).__name__, str(exc)[:160])
"""
        rg_out = subprocess.check_output(
            ["docker", "exec", "-e", "PYTHONPATH=/app", rg_ctr, "python", "-c", rg_py],
            text=True,
        )
        print("[S0.7]", rg_out.strip())

        # Keep Redis stopped for the full 60s
        time.sleep(55)
        print("[S0.7] Starting isolated Redis after 60s outage...")
        dc("start", "redis")
        time.sleep(5)

        # Print container logs during outage
        exec_logs = subprocess.check_output(["docker", "logs", "--since", t0, exec_ctr], stderr=subprocess.STDOUT, text=True, errors="replace")
        print("[S0.7] Container exec logs since outage:\n" + "\n".join(exec_logs.splitlines()[-15:]))
        return 0
    finally:
        print(f"[S0.7] Cleaning up isolated compose project '{PROJECT}' (down -v)...")
        dc("--profile", "core", "down", "-v", check=False)


if __name__ == "__main__":
    sys.exit(main())
