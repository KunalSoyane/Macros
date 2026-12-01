# Macros Phase 4i Part 1 Audit Report (Tier 0 + Tier U Part A)

**Date:** 2026-12-01 (IST)  
**Branch:** `live-readiness`  
**Mode:** Paper only (`MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false`)  
**Note:** Executed off-hours (16:40–17:26 IST; NSE market closed). Live market-hours WebSocket tick streaming in U4 is marked **DEFERRED** with exact Monday 09:20–15:00 IST command.

---

## Summary Table

| Item | Finding | Status | Raw Output (Summary) |
| :--- | :--- | :--- | :--- |
| **T0.1 Images** | Rebuilt all 8 `core` profile images from `HEAD` (`63254bf14ccf0a4ddb887fcbbb6f7b560565ffc6`) and force-recreated. All 8 `build.git-sha` labels match `HEAD`; 351/351 `(container, file)` MD5 checks across 57 non-test files changed since `c56bea3` match `HEAD` (10 files CRLF-normalized); `EXECUTION MODE: PAPER` in `core` & `exec`; `validate_required_startup_env OK` in all 8 services. | **CONFIRMED** | `HEAD: 63254bf14ccf0a4ddb887fcbbb6f7b560565ffc6`; `8/8` labels match; `ALL 351 (container, file) MD5 CHECKS MATCHED HEAD 100%!` |
| **T0.2 Feed failures** | Since rebuild (`16:53:11 IST`), `core` ran 0 cycles (`Market closed outside 09:00 - 15:30 IST`), so 0 symbols were skipped. Inspected `core/data/client_upstox.py` and `core/engine.py`: per-symbol retry was bounded at 0 retries (1 attempt, 10s timeout; upgraded to bounded 3-attempt retry in U3). | **CONFIRMED** | `0 cycles since rebuild (market closed)`; `0 retries / 1 attempt` before U3 |
| **T0.3 Redis outage** | During real 95s `docker stop macros-redis-1` drill, `core` idled (market closed), `exec` idled (flat, past 15:00), `risk-guard` `/health` returned `200`, and `exec-watchdog` logged 2 `CRITICAL` lines without crashing. Unit drill tests (`tests/test_phase4i_tier0.py`) prove `PositionManager` continues SL/TP monitoring from Postgres, `RiskGuard` raises `ConnectionError` (fail closed), and `TradingEngine.run_cycle()` aborts fast (`status=FAILED`, `proposals_generated=0`). | **CONFIRMED** | `3 passed` in `test_phase4i_tier0.py` (`PositionManager` SL exit + `RiskGuard` `ConnectionError` + `TradingEngine` `FAILED`) |
| **T0.4 Watchdog drill** | Pointed `exec-watchdog` container at local mock Discord webhook (`host.docker.internal:18899`) during 95s `docker stop macros-redis-1`. Watchdog logged `[CRITICAL] watchdog cannot read Redis` twice (at 30s and 60s), and mock Discord received **exactly 1 outage alert** (`11:34:51Z`) and **1 recovery alert** (`11:36:33Z`). | **CONFIRMED** | `MOCK DISCORD RECEIVED (2 messages)`: `#1 🚨 CRITICAL: watchdog cannot read Redis`, `#2 ✅ RECOVERED: watchdog Redis connection restored` |
| **U1. Historical & Intraday Candle V3** | Probed 5 symbols (`RELIANCE`, `TCS`, `INFY`, `HDFCBANK`, `OLAELEC`) on `/v3/historical-candle/.../minutes/{1,5}` and `/v3/historical-candle/intraday/.../minutes/{1,5}`: `200 OK` without static IP (`49.7–186.2ms`), newest-first ordering, `+05:30` IST offset, ~31d max range per request (`60d`/`90d` -> `400 UDAPI1148`), minute depth starts Jan 2022 (`2021-12` -> 0 bars), intraday returns `375` 1m / `75` 5m bars. | **CONFIRMED** | `5/5` symbols `200 OK`; `1m_31d: 200 (7195)`; `1m_60d: 400 (UDAPI1148)`; `1m_2022: 200 (2250)`; `1m_2021: 200 (0)` |
| **U2. Quotes V3 (54 symbols)** | Probed `/v3/market-quote/ltp`, `/v3/market-quote/ohlc?interval={1d,I1}`, and `/v3/market-quote/quotes` for all 54 equity symbols in 1 bulk call (limit 500): `54/54` `200 OK` in `47.8–70.6ms`. `ltp` lacks `last_trade_time`; `quotes` provides `last_trade_time` (epoch ms) + `timestamp` (ISO IST) for `exec` stale-quote age. `RELIANCE`/`TCS`/`INFY`/`HDFCBANK` `ltp == 1m close`; `OLAELEC` `30.48` vs `30.62`. | **CONFIRMED** | `LTP_V3: 54/54 (70.6ms)`; `OHLC_V3_I1: 54/54 (47.8ms)`; `FULL_V3: 54/54 (67.4ms)` |
| **U3. Failed symbols & retry** | Probed all 54 symbols (including `OLAELEC`) on V2 intraday 1m: `54/54` returned `200 OK` with `375` bars (failure on 2026-11-26 was transient, not symbol/suspension). Added bounded 3-attempt `_get_with_retry` with `429 Retry-After` (capped at 5s) + `5xx`/network backoff in `core/data/client_upstox.py` + 4 tests (`test_upstox_retry.py`). | **CONFIRMED** | `V2 Intraday 1m: 54/54 ok`; `test_upstox_retry.py: 4 passed` |
| **U4. Market Data Feed V3 WS** | Grepped `macros/` for old v2 feed (`0` matches). Probed `GET /v3/feed/market-data-feed/authorize` (`200 OK`, `98.3ms`, `wss://wsfeeder-api.upstox.com/...`). Built optional `UpstoxMarketFeedV3Client` (`core/data/feed_v3.py`) behind `UPSTOX_WS_FEED_ENABLED=False` (default OFF) with LTPC protobuf decoder + 4 unit tests. 30s `exec` monitor should stay on V3 REST bulk quotes (stateless, 67ms). **Live 5-symbol tick rate/latency/reconnect test: DEFERRED** (market closed). | **DEFERRED** (live ticks); **CONFIRMED** (client + authorize + v2 grep) | `authorize: 200 (98.3ms)`; `test_upstox_feed_v3.py: 4 passed`; live stream **DEFERRED** to Mon 09:20–15:00 IST |
| **U5. Instruments & tick_size** | Downloaded `NSE.json.gz` (`200 OK`, `343.7ms`, `2,797` `NSE_EQ` `EQ` instruments). `51/54` resolved directly; `3/54` (`TATAMOTORS`->`TMPV`, `IOCL`->`IOC`, `GMRINFRA`->`GMRAIRPORT`) resolved via ISIN fallback. Discovered `tick_size` in `NSE.json.gz` is in **paise** (`1.0`=₹0.01 .. `100.0`=₹1.00) and `exec/upstox_broker.py` hardcoded `0.05` (and passed unexpected `redis_client=` kwarg to `resolve_instrument_key`). Fixed both and added 5 tests (`test_upstox_tick_and_cache.py`). | **CONFIRMED** | `54/54` ISIN keys resolved; `7 passed` (`test_upstox_tick_and_cache.py` + `test_instrument_master_cache.py`) |
| **U6. Market status & holidays** | Probed `/v2/market/holidays` (`200`), `/v2/market/timings/{date}` (`200`), `/v2/market/status/NSE` (`200`). Wired `is_regular_nse_session()` into `UpstoxDataClient` and `TradingEngine` (`_filter_valid_warmup_candles`, `_get_trading_days_lookback`) with bar-count fallback when offline. Tested `2026-11-08` (70-min Sunday Muhurat -> `False`), `2026-11-10` (holiday, NSE absent -> `False`), `2026-12-01` (375-min -> `True`). | **CONFIRMED** | `test_upstox_market_calendar.py: 3 passed`; live timings `2026-11-08` (70m), `2026-11-10` (no NSE), `2026-12-01` (09:15–15:30 IST) |

---

## Deferred Market-Hours Command (Monday 09:20–15:00 IST)

Run inside `macros-macros-core-1` during NSE market hours to measure live V3 WebSocket LTPC tick rate, wall-clock latency, and forced-disconnect reconnect:

```bash
docker exec -e PYTHONPATH=/app macros-macros-core-1 python -c "
import asyncio, time
from core.data.client_upstox import UpstoxDataClient
from core.data.feed_v3 import UpstoxMarketFeedV3Client
from core.data.instruments import resolve_instrument_key

syms = ['RELIANCE', 'TCS', 'INFY', 'HDFCBANK', 'OLAELEC']
keys = [resolve_instrument_key(s) for s in syms]
client = UpstoxMarketFeedV3Client(token_provider=UpstoxDataClient().get_access_token, enabled=True)
t0 = time.perf_counter()
n = asyncio.run(client.stream_once(keys, max_messages=25))
print(f'Received {n} frames in {time.perf_counter()-t0:.2f}s; latest={len(client.latest_ticks)}')
"
```

---

## Test Verification (Post-Final Edit)

```text
cd macros; python -m pytest tests/test_phase4i_tier0.py tests/test_phase4i_item4_watchdog_drill.py tests/test_upstox_retry.py tests/test_upstox_feed_v3.py tests/test_upstox_tick_and_cache.py tests/test_instrument_master_cache.py tests/test_upstox_market_calendar.py -v --no-cov
22 passed, 1 warning in 8.46s
```
