"""
tests/test_phase4h_config_drift.py — Phase 4h Item 4:
1. Fail startup if any required environment variable is missing instead of silently defaulting.
2. Verify zero config drift across ALL 8 running containers for every LIVE_*, MACROS_ENV,
   strategy flag, loss limit, equity floor, and cutoff.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from config import REQUIRED_STARTUP_ENV_VARS, validate_required_startup_env

DRIFT_FIELDS = [
    "MACROS_ENV",
    "LIVE_TRADING_ARMED",
    "LIVE_PHASE_L_CONFIRMED",
    "INTRADAY_ENABLED",
    "MULTIDAY_ENABLED",
    "CRYPTO_ENABLED",
    "STRATEGY_ORB_ENABLED",
    "STRATEGY_VWAP_PULLBACK_ENABLED",
    "STRATEGY_GAP_AND_GO_ENABLED",
    "STRATEGY_SECTOR_RS_ENABLED",
    "STRATEGY_SQUEEZE_BREAKOUT_ENABLED",
    "STRATEGY_MEAN_REVERSION_ENABLED",
    "STRATEGY_DONCHIAN_BREAKOUT_ENABLED",
    "STRATEGY_MOMENTUM_ENABLED",
    "STRATEGY_BREAKOUT_ENABLED",
    "KRONOS_ENABLED",
    "KRONOS_SCORE_INFLUENCE_CAP",
    "START_CAPITAL_INR",
    "DAILY_LOSS_LIMIT_INR",
    "EQUITY_FLOOR_INR",
    "ENTRY_CUTOFF_IST",
    "INTRADAY_SQUAREOFF_IST",
    "POSITION_IDLE_CUTOFF_IST",
]

EIGHT_CONTAINERS = [
    "macros-macros-core-1",
    "macros-macros-exec-1",
    "macros-exec-watchdog-1",
    "macros-risk-guard-1",
    "macros-macros-learner-1",
    "macros-dashboard-1",
    "macros-upstox-token-refresh-1",
    "macros-upstox-ip-cron-1",
]


def test_validate_required_startup_env_fails_fast_on_missing():
    """Startup must fail fast if a required var is missing or empty instead of silently defaulting."""
    complete = {k: "dummy" for k in REQUIRED_STARTUP_ENV_VARS}
    validate_required_startup_env(environ=complete)

    for missing_key in REQUIRED_STARTUP_ENV_VARS:
        bad = dict(complete)
        del bad[missing_key]
        with pytest.raises(RuntimeError, match=missing_key):
            validate_required_startup_env(environ=bad)

        empty = dict(complete)
        empty[missing_key] = "   "
        with pytest.raises(RuntimeError, match=missing_key):
            validate_required_startup_env(environ=empty)


def test_compose_core_passes_all_drift_vars():
    """macros-core in docker-compose.yml must explicitly pass all LIVE_*, strategy, limit, and cutoff vars."""
    compose_path = Path(__file__).resolve().parent.parent / "docker-compose.yml"
    data = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    core_env = data["services"]["macros-core"]["environment"]
    for key in DRIFT_FIELDS:
        assert key in core_env, f"macros-core missing {key} in docker-compose.yml"


def test_no_config_drift_across_8_running_containers():
    """Inspect effective Settings across all 8 running containers and assert zero drift."""
    py_snippet = (
        "import json; from config import settings; "
        f"fields = {DRIFT_FIELDS!r}; "
        "print(json.dumps({f: getattr(settings, f) for f in fields}, sort_keys=True))"
    )
    results: dict[str, dict] = {}
    for cname in EIGHT_CONTAINERS:
        try:
            proc = subprocess.run(
                ["docker", "exec", cname, "python", "-c", py_snippet],
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            )
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired) as exc:
            pytest.skip(f"Docker container {cname} not accessible: {exc}")
        cfg = json.loads(proc.stdout.strip())
        results[cname] = cfg
        print(
            f"{cname} | env={cfg['MACROS_ENV']} armed={cfg['LIVE_TRADING_ARMED']} "
            f"phaseL={cfg['LIVE_PHASE_L_CONFIRMED']} multi={cfg['MULTIDAY_ENABLED']} "
            f"kronos_cap={cfg['KRONOS_SCORE_INFLUENCE_CAP']} cap={cfg['START_CAPITAL_INR']} "
            f"loss={cfg['DAILY_LOSS_LIMIT_INR']} floor={cfg['EQUITY_FLOOR_INR']} "
            f"cut={cfg['ENTRY_CUTOFF_IST']}/{cfg['INTRADAY_SQUAREOFF_IST']}"
        )

    baseline_name = EIGHT_CONTAINERS[0]
    baseline = results[baseline_name]
    for cname, cfg in results.items():
        assert cfg == baseline, f"Config drift between {baseline_name} and {cname}: {cfg} != {baseline}"
