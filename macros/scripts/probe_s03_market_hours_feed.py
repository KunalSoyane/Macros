"""
scripts/probe_s03_market_hours_feed.py — Read-only market-hours feed diagnostic (S0.3).

Calls the exact TradingEngine equity fetch path (fetch_intraday_candles -> <51 bars
early-session historical 1m supplement -> resample_1m_to_timeframe) for all 54 NSE
symbols every 5 minutes during market hours (09:20-15:00 IST) and logs every failure
with HTTP status, redacted response body prefix (200 chars), attempt number, and endpoint.

Read-only: no DB writes, no Redis writes, no orders.
"""
from __future__ import annotations

import argparse
from datetime import datetime, time as dt_time, timedelta, timezone
import logging
import sys
import time
import zoneinfo

from core.data.client_upstox import UpstoxDataClient
from core.data.resampler import resample_1m_to_timeframe
from core.engine import DEFAULT_ACTIVE_INSTRUMENTS, TradingEngine

IST = zoneinfo.ZoneInfo("Asia/Kolkata")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("probe_s03")


def run_one_cycle(client: UpstoxDataClient, tf: str = "5m") -> dict[str, int]:
    equity_syms = [
        d["symbol"]
        for d in DEFAULT_ACTIVE_INSTRUMENTS
        if isinstance(d, dict) and d.get("segment", "EQUITY") == "EQUITY"
    ]
    ok_count = 0
    fail_count = 0
    for sym in equity_syms:
        try:
            raw_candles = client.fetch_intraday_candles(symbol=sym)
            resampled_check = resample_1m_to_timeframe(raw_candles, timeframe=tf, exclude_in_progress=True)
            if len(resampled_check) < 51:
                now_hist = datetime.now(timezone.utc)
                session_checker = getattr(client, "is_regular_nse_session", None)
                from_date_hist = TradingEngine._get_trading_days_lookback(
                    n_sessions=5, ref_dt=now_hist, session_checker=session_checker
                )
                hist_candles = client.fetch_historical_candles(
                    instrument_key=None,
                    symbol=sym,
                    from_date=from_date_hist,
                    to_date=now_hist,
                    interval="1minute",
                )
                by_ts = {c.ts: c for c in hist_candles}
                for c in raw_candles:
                    by_ts[c.ts] = c
                raw_candles = sorted(by_ts.values(), key=lambda c: c.ts)
                today_ist = datetime.now(timezone.utc).astimezone(IST).date()
                raw_candles = TradingEngine._filter_valid_warmup_candles(
                    raw_candles, today_ist, session_checker=session_checker
                )

            if not raw_candles:
                fail_count += 1
                meta = client.get_last_fetch_meta(sym)
                logger.warning(
                    "FAIL_EMPTY sym=%s status=%s attempt=%s endpoint=%s body=%r",
                    sym, meta.get("http_status"), meta.get("attempt"), meta.get("endpoint"), meta.get("body_prefix"),
                )
                continue

            resampled = resample_1m_to_timeframe(raw_candles, timeframe=tf, exclude_in_progress=True)
            if len(resampled) < 51:
                fail_count += 1
                meta = client.get_last_fetch_meta(sym)
                logger.warning(
                    "FAIL_SHORT_WARMUP sym=%s bars_1m=%d bars_%s=%d status=%s endpoint=%s",
                    sym, len(raw_candles), tf, len(resampled), meta.get("http_status"), meta.get("endpoint"),
                )
                continue

            ok_count += 1
        except Exception as exc:
            fail_count += 1
            meta = client.get_last_fetch_meta(sym)
            logger.error(
                "FAIL_EXC sym=%s exc=%r status=%s attempt=%s endpoint=%s body=%r",
                sym, exc, meta.get("http_status"), meta.get("attempt"), meta.get("endpoint"), meta.get("body_prefix"),
            )

    logger.info("CYCLE_SUMMARY total=%d ok=%d failed=%d", len(equity_syms), ok_count, fail_count)
    return {"total": len(equity_syms), "ok": ok_count, "failed": fail_count}


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only 54-symbol market-hours feed probe (S0.3)")
    parser.add_argument("--once", action="store_true", help="Run a single cycle and exit")
    parser.add_argument("--interval-sec", type=int, default=300, help="Cycle interval in seconds (default 300)")
    args = parser.parse_args()

    client = UpstoxDataClient()
    if args.once:
        run_one_cycle(client)
        return

    logger.info("Starting full-session S0.3 probe (09:20-15:00 IST, interval=%ds)...", args.interval_sec)
    while True:
        now_ist = datetime.now(timezone.utc).astimezone(IST)
        if now_ist.time() > dt_time(15, 0):
            logger.info("Past 15:00 IST (%s) — probe complete.", now_ist.strftime("%H:%M:%S"))
            break
        if now_ist.time() >= dt_time(9, 20):
            run_one_cycle(client)
        else:
            logger.info("Waiting for 09:20 IST (now=%s)...", now_ist.strftime("%H:%M:%S"))
        time.sleep(args.interval_sec)


if __name__ == "__main__":
    main()
