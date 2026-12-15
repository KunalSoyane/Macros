# Macros Phase 4i Step 0 Audit Report (Pre-Part 2)

**Date:** 2026-12-01 (IST)  
**Branch:** `live-readiness`  
**Mode:** Paper only (`MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false`)  
**Note:** Executed off-hours (22:18–22:51 IST; NSE market closed). Market-hours probes in S0.3 and S0.6 are marked **DEFERRED** with exact commands for Wed 2 Dec, 09:20–15:00 IST.

---

## Summary Table

| Item | Finding | Status | Raw Output (Summary) |
| :--- | :--- | :--- | :--- |
| **S0.1 Rebuild & MD5** | Rebuilt all 8 `core` profile images from `HEAD` (`fbc63f63258f82c8c8675fed03864edc05df2d8b`) and force-recreated. `8/8` `build.git-sha` labels match `HEAD`; `367/367` `(container, file)` MD5 checks across all `59` app files changed since `c56bea3` match `HEAD` 100%; `EXECUTION MODE: PAPER` in `core` & `exec`; `validate_required_startup_env OK` in all 8 services. Count explanation: `70` total non-test/docs/scripts files changed since `c56bea3` (`64` at Phase 4g before later commits); excluding `Dockerfile`s, `.dockerignore`, `.gitignore`, `docker-compose.yml`, and root `scripts/audit/lag_probe.py` leaves `59` app files copied into containers (`57` in Part 1 + `core/data/feed_v3.py` + `core/data/client_upstox.py`). | **CONFIRMED** | `HEAD: fbc63f63258f82c8c8675fed03864edc05df2d8b`; `8/8` labels match; `ALL 367 (container, file) MD5 CHECKS MATCHED HEAD 100%!` |
| **S0.2 Full test suite** | Initial run on `HEAD` (`bd8fec3`) had `12 failed, 719 passed, 27 skipped` (all 12 failures caused by uncommitted local edits in `macros/tests/conftest.py` setting `START_CAPITAL_INR=25000.0` / `EQUITY_FLOOR_INR=20000.0`, tripping KillSwitch on 10k tests). Reverted `conftest.py` (`git checkout -- macros/tests/conftest.py`) and re-ran all 7 affected test files: `59 passed, 0 failed`. The 27 skips are host-unavailable Postgres (22), Redis (3), and Docker-container env/drift checks (2). | **CONFIRMED** | Initial: `12 failed, 719 passed, 27 skipped`; After `conftest.py` revert: `59 passed` on all affected files; S0.3/S0.8 tests: `9 passed` |
| **S0.3 Failure causes & probe** | Updated `core/engine.py` `"Market data feed failed / empty for ..."` warning and `UpstoxDataClient.last_fetch_meta` (`core/data/client_upstox.py`) to include `http_status`, redacted `body_prefix` (200 chars), `attempt`, and `endpoint`. Added `test_feed_failure_warning_includes_status_body_attempt_endpoint`. Created read-only market-hours script `macros/scripts/probe_s03_market_hours_feed.py`. Live market-hours run **DEFERRED** to Wed 2 Dec 09:20–15:00 IST (do not claim 2026-11-26 failures were transient). | **DEFERRED** (live session); **CONFIRMED** (logging + script + test) | `test_upstox_retry.py: 5 passed`; script `macros/scripts/probe_s03_market_hours_feed.py` |
| **S0.4 Missing bars (2026-11-12)** | Queried `candles` DB for `2026-11-12` `15:28` & `15:29` IST across all 54 symbols: `0` missing symbol-minutes in DB (filled by Phase 4i backfill). On `2026-12-01` intraday (15-symbol sample), `210 / 5,625` (`3.7%`) 1m bars have `volume == 0`. `CandleValidator.validate_single()` (`core/data/validator.py:90`) only rejects `volume < 0` on 1m bars (never drops `volume == 0` 1m bars); 5m resampling carries valid OHLC if any 1m bar in the bucket is non-empty. | **CONFIRMED** | `DB 2026-11-12 15:28/15:29 missing: 0`; `2026-12-01 sample: total_1m=5625, zero_vol=210 (3.7%)` |
| **S0.5 Corporate actions** | Across 54 symbols (`2026-05-04`..`2026-11-26`, 143 days): `5` close-to-close jumps > 12% (`JPPOWER +19.78%/-13.50%`, `OLAELEC +19.63%`, `SAIL +14.83%`, `YESBANK -14.53%`), `0` open gaps > 10%. `TATAMOTORS`, `IOCL`, `GMRINFRA` each have `143` continuous days with `0` >10% gaps. Upstox historical API is **adjusted** for splits/bonuses (`INFY` 2018-09-04 bonus: `717.13 -> 737.15`) but **NOT adjusted for demergers** (`TATAMOTORS`/`TMPV` 2025-10-14 demerger: `660.75 -> 400.00`, `-39.5%`). Proposed Part 4 exclusion rule: exclude symbol-sessions with `abs(open_t - close_{t-1})/close_{t-1} > 0.15`. | **CONFIRMED** | `C2C > 12%: 5`, `Open gap > 10%: 0`, `TATAMOTORS/IOCL/GMRINFRA: 143 days each`; `TATAMOTORS 2025-10-13->14: 660.75 -> 400.00` |
| **S0.6 Quote age vs 1m candle** | Off-hours (22:39 IST) `/v3/market-quote/quotes` returned `q.ts=2026-12-01T22:39:06.014+05:30` and `last_trade_time=15:52:10..15:59:58+05:30` (`age=23,946s..24,415s`) vs `last_1m=15:29:00+05:30`. `last_trade_time` CAN be >60s old for illiquid symbols on a healthy feed (false stale alarm). Proposed rule: fresh iff `(now - quote.timestamp) <= 60s` AND `(now - max(quote.last_trade_time, last_1m_candle_ts)) <= 300s`. Market-hours check across 54 symbols **DEFERRED** to Wed 2 Dec 09:20–15:00 IST. | **DEFERRED** (live market hours); **CONFIRMED** (off-hours schema/rule) | `q.ts=22:39:06+05:30`, `ltt=15:52..15:59+05:30`, `last_1m=15:29:00+05:30` |
| **S0.7 Redis outage w/ open pos** | Ran `macros/scripts/drill_s07_redis_outage_open_pos.py` in isolated compose project `macros_s07_drill` (own Postgres & Redis, seeded `RELIANCE` LONG qty=5 SL=1280, mocked quote 1275, stopped Redis 60s, then `down -v`). `macros-exec` logged `continuing SL/TP position monitoring from Postgres` and closed Trade #1 at SL (`-₹109.42`), while `RiskGuard` failed closed (`ConnectionError`). | **CONFIRMED** | `Trade #1 (RELIANCE) closed: 🛑 STOP LOSS HIT | Net PnL: -₹109.42`; `RISK_GUARD_FAIL_CLOSED= ConnectionError` |
| **S0.8 Calendar caching** | Confirmed `fetch_market_holidays()` and `fetch_market_timings()` cache per IST day (only 1 HTTP call each across 54 symbols; `calendar_time_sec_cycle < 0.5s`). Reduced timeout to `1.5s`, `max_attempts=1`, and cached negative result per IST day so API failure falls back to bar-count heuristic in `< 2s` across all 54 symbols without stalling `run_cycle`. Added `test_calendar_cached_per_ist_day_and_fast_fallback_under_2s`. | **CONFIRMED** | `test_upstox_market_calendar.py: 4 passed` (`54` calls -> `1` HTTP call; timeout fallback `< 2.0s`) |
| **S0.9 upstox_broker.py audit** | Public methods of `UpstoxLiveBroker` (`exec/upstox_broker.py`): `__init__`, `execute_order` (called in `test_upstox_live_broker.py`, `test_phase4_audit_invariants.py`, `test_upstox_tick_and_cache.py`), `place_exit_order` (called in `test_upstox_live_broker.py`), `check_exit_order_idempotency` (**never called directly in any test**; only mocked via `MagicMock` in `test_phase4_audit_invariants.py:758`). None of `UpstoxLiveBroker`'s HTTP paths have executed against real Upstox/Sandbox yet (U10). | **CONFIRMED** | `check_exit_order_idempotency` has 0 direct unit test calls; 0 live/sandbox HTTP runs |

---

## Deferred Market-Hours Commands (Wed 2 Dec, 09:20–15:00 IST)

### S0.3 — Full-Session 54-Symbol Feed Failure Probe (every 5 min, read-only)
```bash
docker exec -e PYTHONPATH=/app macros-macros-core-1 python /app/scripts/probe_s03_market_hours_feed.py
```
*(Or single cycle check: `docker exec -e PYTHONPATH=/app macros-macros-core-1 python /app/scripts/probe_s03_market_hours_feed.py --once`)*

### S0.6 — Market-Hours Quote `last_trade_time` Age vs Last 1m Candle Time (54 symbols)
```bash
docker exec -e PYTHONPATH=/app macros-macros-core-1 python -c "
from datetime import datetime, timezone
from urllib.parse import quote
import zoneinfo, httpx
from core.data.client_upstox import UpstoxDataClient
from core.data.instruments import resolve_instrument_key
from core.engine import DEFAULT_ACTIVE_INSTRUMENTS

IST = zoneinfo.ZoneInfo('Asia/Kolkata')
tok = UpstoxDataClient().get_access_token()
h = {'Accept': 'application/json', 'Authorization': f'Bearer {tok}'}
syms = [d['symbol'] for d in DEFAULT_ACTIVE_INSTRUMENTS if isinstance(d, dict) and d.get('segment', 'EQUITY') == 'EQUITY']
keys = [resolve_instrument_key(s) for s in syms]
q_data = httpx.get(f'https://api.upstox.com/v3/market-quote/quotes?instrument_key={quote(\",\".join(keys), safe=\",\")}', headers=h, timeout=15.0).json().get('data', {})
by_tok = {v.get('instrument_token'): v for v in q_data.values() if isinstance(v, dict)}
now_utc = datetime.now(timezone.utc)
for s in syms:
    ik = resolve_instrument_key(s)
    q = by_tok.get(ik, {})
    ltt_ms = q.get('last_trade_time')
    ltt_dt = datetime.fromtimestamp(int(ltt_ms)/1000.0, tz=timezone.utc).astimezone(IST) if ltt_ms else None
    age = (now_utc - ltt_dt.astimezone(timezone.utc)).total_seconds() if ltt_dt else None
    age_str = f'{age:.1f}s' if age is not None else 'None'
    c = httpx.get(f'https://api.upstox.com/v3/historical-candle/intraday/{quote(ik, safe=\"\")}/minutes/1', headers=h, timeout=10.0).json().get('data', {}).get('candles', [])
    print(f'{s:12s} | q.ts={q.get(\"timestamp\")} | ltt={ltt_dt.isoformat() if ltt_dt else None} | age={age_str} | last_1m={c[0][0] if c else None}')
"
```
