"""
scripts/audit/lag_probe.py — Read-only API and data-lag probe for Macros audit.

Investigates exchange-vs-bot price lag and staleness for HAL and SAIL.
Rate-limited to <= 1 request/second.
NEVER prints or logs tokens, secrets, or passwords.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import socket
import struct
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

# Timezones
UTC = timezone.utc
IST = timezone(timedelta(hours=5, minutes=30))

# Upstox V2 instrument keys
INSTRUMENT_KEYS = {
    "HAL": "NSE_EQ|INE066F01020",
    "SAIL": "NSE_EQ|INE114A01011",
}

UPSTOX_V2_BASE = "https://api.upstox.com/v2"


def get_ntp_offset(timeout: float = 2.0) -> tuple[str | None, float | None]:
    """Query standard NTP pool to determine local host clock offset."""
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client.settimeout(timeout)
    data = b"\x1b" + 47 * b"\0"
    for server in ("pool.ntp.org", "time.google.com", "time.windows.com"):
        try:
            t0 = time.time()
            client.sendto(data, (server, 123))
            resp, _ = client.recvfrom(1024)
            t1 = time.time()
            if resp:
                unpacked = struct.unpack("!12I", resp[0:48])
                ntp_sec = unpacked[10] + float(unpacked[11]) / 2**32 - 2208988800
                offset = ntp_sec - (t0 + t1) / 2.0
                return server, round(offset, 4)
        except Exception:
            continue
    return None, None


def get_container_clock_drift() -> float | None:
    """Compare local host time against Docker container time."""
    try:
        t_host_start = time.time()
        res = subprocess.run(
            ["docker", "exec", "macros-macros-core-1", "python", "-c", "import time; print(time.time())"],
            capture_output=True,
            text=True,
            timeout=5.0,
        )
        t_host_end = time.time()
        if res.returncode == 0:
            c_time = float(res.stdout.strip())
            h_time = (t_host_start + t_host_end) / 2.0
            drift = c_time - h_time  # positive = container ahead of host
            return round(drift, 4)
    except Exception:
        pass
    return None


def fetch_latest_1m_candle(symbol: str) -> dict[str, Any]:
    """
    Fetch the latest 1-minute intraday candle from Upstox public intraday endpoint.
    URL: /v2/historical-candle/intraday/{instrument_key}/1minute
    """
    inst_key = INSTRUMENT_KEYS.get(symbol)
    if not inst_key:
        return {"error": f"Unknown symbol {symbol}"}

    url = f"{UPSTOX_V2_BASE}/historical-candle/intraday/{inst_key}/1minute"
    try:
        with httpx.Client(timeout=8.0) as client:
            resp = client.get(url, headers={"Accept": "application/json"})
            if resp.status_code == 200:
                candles = resp.json().get("data", {}).get("candles", [])
                if candles:
                    latest = candles[0]  # newest candle is at index 0
                    ts_str = latest[0]
                    dt = datetime.fromisoformat(ts_str)
                    now_ist = datetime.now(IST)
                    # A candle is in-progress if the current wall-clock minute matches the candle start minute
                    is_in_progress = (now_ist.date() == dt.date()) and (
                        now_ist.hour == dt.hour and now_ist.minute == dt.minute
                    )
                    return {
                        "ts": ts_str,
                        "epoch_ts": dt.timestamp(),
                        "open": float(latest[1]),
                        "high": float(latest[2]),
                        "low": float(latest[3]),
                        "close": float(latest[4]),
                        "volume": float(latest[5]),
                        "is_in_progress": is_in_progress,
                        "total_candles": len(candles),
                    }
            return {"error": f"HTTP {resp.status_code}: {resp.text[:120]}"}
    except Exception as exc:
        return {"error": str(exc)}


def fetch_broker_ltp(symbol: str) -> dict[str, Any]:
    """
    Attempt to fetch real-time LTP quote via /v2/market-quote/ltp.
    Requires active access token. If unauthenticated, reports UNVERIFIED.
    """
    redis_pw = os.getenv("REDIS_PASSWORD", "")
    inst_key = INSTRUMENT_KEYS.get(symbol)
    token = os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
    if not token:
        # Check Redis inside container
        try:
            res = subprocess.run(
                ["docker", "exec", "-e", f"REDISCLI_AUTH={redis_pw}", "macros-redis-1", "redis-cli", "GET", "upstox:access_token"],
                capture_output=True,
                text=True,
                timeout=3.0,
            )
            val = res.stdout.strip()
            if val and "NOAUTH" not in val and val != "nil":
                token = val
        except Exception:
            pass

    if not token or token.startswith("paper_"):
        return {
            "ltp": "UNVERIFIED",
            "ts": "UNVERIFIED",
            "reason": "UPSTOX_ACCESS_TOKEN not present/unauthenticated (LTP endpoint requires bearer token)",
        }

    url = f"{UPSTOX_V2_BASE}/market-quote/ltp?instrument_key={inst_key}"
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    try:
        with httpx.Client(timeout=5.0) as client:
            resp = client.get(url, headers=headers)
            if resp.status_code == 200:
                data = resp.json().get("data", {})
                for k, v in data.items():
                    if symbol in k or inst_key in k:
                        return {
                            "ltp": float(v.get("last_price", 0.0)),
                            "ts": datetime.now(IST).isoformat(),
                        }
            return {"ltp": "UNVERIFIED", "ts": "UNVERIFIED", "reason": f"HTTP {resp.status_code}"}
    except Exception as exc:
        return {"ltp": "UNVERIFIED", "ts": "UNVERIFIED", "reason": str(exc)}


def get_sniper_cached_price(symbol: str) -> tuple[float | None, float | None, str]:
    """
    Query the exact price and timestamp that PositionManager (Sniper) reads.
    Reads from Redis key candles:5m:{symbol}.
    """
    try:
        redis_pw = os.getenv("REDIS_PASSWORD", "")
        res = subprocess.run(
            ["docker", "exec", "-e", f"REDISCLI_AUTH={redis_pw}", "macros-redis-1", "redis-cli", "GET", f"candles:5m:{symbol}"],
            capture_output=True,
            text=True,
            timeout=3.0,
        )
        stdout = res.stdout.strip()
        lines = [line for line in stdout.splitlines() if not line.startswith("Warning:")]
        clean_json = "\n".join(lines).strip()
        if clean_json and clean_json != "nil":
            arr = json.loads(clean_json)
            if arr and isinstance(arr, list):
                last_c = arr[-1]
                return float(last_c.get("close", 0.0)), float(last_c.get("ts", 0.0)), "redis_candles:5m"
    except Exception:
        pass

    # Fallback to database Position record
    try:
        res = subprocess.run(
            [
                "docker",
                "exec",
                "macros-postgres-1",
                "psql",
                "-U",
                "macros",
                "-d",
                "macros",
                "-t",
                "-c",
                f"SELECT current_price, EXTRACT(EPOCH FROM updated_at) FROM positions WHERE symbol = '{symbol}' AND is_open = true;",
            ],
            capture_output=True,
            text=True,
            timeout=3.0,
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = res.stdout.strip().split("|")
            if len(parts) >= 2:
                return float(parts[0].strip()), float(parts[1].strip()), "db_position"
    except Exception:
        pass

    return None, None, "none"


def is_market_open_ist() -> bool:
    """Check if Indian equity market is currently open (09:15 - 15:30 IST, Mon-Fri)."""
    now_ist = datetime.now(IST)
    if now_ist.weekday() >= 5:
        return False
    market_open = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
    market_close = now_ist.replace(hour=15, minute=30, second=0, microsecond=0)
    return market_open <= now_ist <= market_close


def run_probe(duration_sec: int = 600, interval_sec: int = 15, output_csv: Path | None = None) -> list[dict[str, Any]]:
    """
    Run sampling probe every interval_sec seconds up to duration_sec seconds.
    Rate-limited: maximum 1 request per second.
    """
    if output_csv is None:
        output_csv = Path(__file__).resolve().parents[2] / "docs" / "reports" / "lag_probe.csv"

    output_csv.parent.mkdir(parents=True, exist_ok=True)

    market_open = is_market_open_ist()
    now_ist = datetime.now(IST)
    print(f"[{now_ist.strftime('%Y-%m-%d %H:%M:%S IST')}] Market Open: {market_open}")
    if not market_open:
        print("Market is closed. Running one baseline sample and skipping live multi-sample loop.")
        duration_sec = interval_sec  # Run single baseline iteration

    fieldnames = [
        "timestamp_utc",
        "timestamp_ist",
        "ntp_offset_sec",
        "container_drift_sec",
        "symbol",
        "candle_1m_ts",
        "candle_1m_close",
        "is_candle_in_progress",
        "broker_ltp",
        "broker_ltp_ts",
        "sniper_price",
        "sniper_source_ts",
        "staleness_sec",
        "price_diff_inr",
        "price_diff_bps",
    ]

    samples: list[dict[str, Any]] = []
    start_time = time.time()
    end_time = start_time + duration_sec

    # Open CSV for appending / writing
    write_header = not output_csv.exists() or output_csv.stat().st_size == 0
    csv_file = open(output_csv, "w", newline="", encoding="utf-8")
    writer = csv.DictWriter(csv_file, fieldnames=fieldnames)
    if write_header:
        writer.writeheader()
    csv_file.flush()

    sample_count = 0
    try:
        while time.time() < end_time:
            iter_start = time.time()
            now_utc = datetime.now(UTC)
            now_ist = datetime.now(IST)

            # Query NTP offset and clock drift
            _, ntp_offset = get_ntp_offset(timeout=1.5)
            container_drift = get_container_clock_drift()

            for sym in ("HAL", "SAIL"):
                # 1. Fetch latest 1m intraday candle
                c1m = fetch_latest_1m_candle(sym)
                time.sleep(1.0)  # Rate limit: <= 1 req/sec

                # 2. Fetch broker LTP quote
                ltp_data = fetch_broker_ltp(sym)

                # 3. Fetch Sniper price from Redis / DB
                sniper_price, sniper_ts, _ = get_sniper_cached_price(sym)

                candle_close = c1m.get("close")
                candle_ts = c1m.get("ts")
                is_in_prog = c1m.get("is_in_progress")
                epoch_ts = c1m.get("epoch_ts")

                staleness_sec: float | str = "UNVERIFIED"
                if epoch_ts:
                    staleness_sec = round(now_utc.timestamp() - epoch_ts, 2)

                price_diff_inr: float | str = "UNVERIFIED"
                price_diff_bps: float | str = "UNVERIFIED"
                if sniper_price is not None and candle_close is not None and candle_close > 0:
                    diff_inr = round(abs(sniper_price - candle_close), 2)
                    diff_bps = round((diff_inr / candle_close) * 10000.0, 2)
                    price_diff_inr = diff_inr
                    price_diff_bps = diff_bps

                row = {
                    "timestamp_utc": now_utc.isoformat(),
                    "timestamp_ist": now_ist.isoformat(),
                    "ntp_offset_sec": ntp_offset if ntp_offset is not None else "UNVERIFIED",
                    "container_drift_sec": container_drift if container_drift is not None else "UNVERIFIED",
                    "symbol": sym,
                    "candle_1m_ts": candle_ts if candle_ts else "UNVERIFIED",
                    "candle_1m_close": candle_close if candle_close is not None else "UNVERIFIED",
                    "is_candle_in_progress": is_in_prog if is_in_prog is not None else "UNVERIFIED",
                    "broker_ltp": ltp_data.get("ltp", "UNVERIFIED"),
                    "broker_ltp_ts": ltp_data.get("ts", "UNVERIFIED"),
                    "sniper_price": sniper_price if sniper_price is not None else "UNVERIFIED",
                    "sniper_source_ts": sniper_ts if sniper_ts is not None else "UNVERIFIED",
                    "staleness_sec": staleness_sec,
                    "price_diff_inr": price_diff_inr,
                    "price_diff_bps": price_diff_bps,
                }
                writer.writerow(row)
                samples.append(row)
                csv_file.flush()

                print(
                    f"[{now_ist.strftime('%H:%M:%S')}] {sym}: 1m_Close={candle_close} | Sniper_Price={sniper_price} "
                    f"| Diff=INR {price_diff_inr} ({price_diff_bps} bps) | Staleness={staleness_sec}s"
                )

            sample_count += 1
            elapsed = time.time() - iter_start
            sleep_needed = max(0.0, interval_sec - elapsed)
            if time.time() + sleep_needed < end_time:
                time.sleep(sleep_needed)
            else:
                break
    finally:
        csv_file.close()

    print(f"\nProbe completed: {len(samples)} rows written to {output_csv}")
    return samples


def main() -> None:
    parser = argparse.ArgumentParser(description="Macros API and Data-Lag Probe")
    parser.add_argument("--duration-sec", type=int, default=600, help="Duration in seconds (default: 600)")
    parser.add_argument("--interval-sec", type=int, default=15, help="Sampling interval in seconds (default: 15)")
    parser.add_argument("--output", type=str, default="", help="Optional CSV output path")
    args = parser.parse_args()

    out_path = Path(args.output) if args.output else None
    run_probe(duration_sec=args.duration_sec, interval_sec=args.interval_sec, output_csv=out_path)


if __name__ == "__main__":
    main()
