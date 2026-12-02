# Macros Phase 4i — STEP 0 for Part 3 Report

- **Branch:** `live-readiness`
- **HEAD:** `36324fbe071b5b60d443dca729d616f3b71f04e7`
- **Mode:** PAPER (`MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false` verified across all 8 services in `docker compose --profile core config`)

---

## S0.1 — HTTP Call Sites, `UpstoxLiveBroker` Host Guard & Pydantic Schema Behavior

### Every HTTP Call Site (`core/`, `exec/`, `login/`, `dashboard/`)
- **`core/`**:
  - `core/alerts/discord.py:79` — `httpx.Client` -> Discord webhook
  - `core/data/client_coindcx.py:81` — `httpx.Client` -> CoinDCX API
  - `core/data/client_upstox.py:90` — `UpstoxDataClient` -> `https://api.upstox.com/v2`
  - `core/data/collector.py:46` — `UpstoxDataClient`
  - `core/data/session_finalizer.py:46` — `UpstoxDataClient`
  - `core/data/feed_v3.py:174` — `httpx.Client` -> `/v3/feed/market-data-feed/authorize`
  - `core/data/instruments.py:210` — `httpx.get` -> `assets.upstox.com`
  - `core/data/upstox_client.py:290` — `UpstoxClient` (unified typed client with `assert_order_host_allowed`)
  - `core/research/fetcher.py:178` — `httpx.Client`
  - `core/research/kronos_client.py:85,121,160` — `httpx.Client`
  - `core/research/llm_router.py:134,191,248,328` — `httpx.Client`
- **`exec/`**:
  - `exec/broker_factory.py:80` — `httpx.Client` -> health check
  - `exec/upstox_broker.py:182,403,447,543` — 4 `httpx.Client` call sites (`execute_order`, `place_exit_order`, `_poll_order_fill`, `check_exit_order_idempotency`)
- **`login/`**:
  - `login/ip_guard.py:34` — `httpx.Client`
  - `login/upstox_ip_updater.py:361` — Selenium dialog URL
  - `login/upstox_login.py:141` — `httpx.Client` -> `/v2/login/authorization/token`
- **`dashboard/`**: 0 matches for `UpstoxClient|UpstoxDataClient|httpx.|requests.|api.upstox.com`.

### Changes & Verification
- Routed `exec/upstox_broker.py` (`UpstoxLiveBroker`) through `UpstoxClient` (`self.upstox_client`, `UPSTOX_PROD_BASE`) and enforced `assert_order_host_allowed(base, macros_env=getattr(settings, "MACROS_ENV", "paper"))` in `execute_order`, `place_exit_order`, and `check_exit_order_idempotency` (commits `bebd34b`, `36324fb`).
- Added `test_s01_upstox_live_broker_blocks_prod_order_in_paper_mode` and `test_s01_models_ignore_extra_fields_and_fail_on_missing_renamed_required` in `tests/test_upstox_client_contract.py`.
- Confirmed Pydantic models ignore unknown extra fields (`extra="ignore"`) and raise `ValidationError` / `UpstoxSchemaError` on missing or renamed required fields.
- Verified: `pytest tests/test_upstox_client_contract.py tests/test_upstox_live_broker.py tests/test_upstox_tick_and_cache.py -v --no-cov` -> `19 passed`.

---

## S0.2 — Egress IP vs Upstox Whitelisted IP & Non-Whitelisted Probe

- **Current egress IP (`api.ipify.org`):** `103.121.240.xxx` (last octet masked)
- **`.env` `UPSTOX_WHITELISTED_IP`:** `'103.121.240.xxx` (stale value with leading single quote and different last octet; `match=False` vs current egress)
- **Upstox app `GET https://api.upstox.com/v2/user/ip` (HTTP 200):**
  - `primary_ip`: `103.121.240.xxx` (updated `2026-11-29 18:33:20`)
  - `secondary_ip`: `103.121.240.xxx` (updated `2026-11-30 18:03:51`)
- **Live endpoints from current egress:**
  - `FUNDS_V3`: `200 OK_200`
  - `HIST_V3`: `200 75` bars
- **Part 1 vs Part 2 contradiction:** `.env` held a stale `UPSTOX_WHITELISTED_IP` (`'103.121.240.xxx` with a leading quote and old last octet), whereas Upstox's server-side whitelist already had the current IP (`secondary_ip` updated `2026-11-30 18:03:51`), explaining why live `FUNDS_V3` and `HIST_V3` returned `200` in Part 2 despite `.env` mismatch.
- **Non-whitelisted egress probe:** **UNVERIFIED live** (no secondary non-whitelisted egress IP/proxy is available on this host). Client IP-not-whitelisted error mapping (`UDAPI100500` -> `UpstoxIPNotWhitelistedError` + freeze key) is verified on fixture/mock in `test_u7_ip_not_whitelisted_maps_error_and_sets_freeze_key`.

---

## S0.3 — Trades-for-Day Second-Level Timestamp Fields

- `upstox_client` Python SDK is **not installed**; Macros uses `httpx` + Pydantic `TradeEntry` (`core/data/upstox_client.py`).
- `TradeEntry` fields and types:
  - `trade_id`: `<class 'str'>`
  - `order_id`: `<class 'str'>`
  - `trading_symbol`: `<class 'str'>`
  - `transaction_type`: `<class 'str'>`
  - `quantity`: `<class 'int'>`
  - `average_price`: `<class 'float'>`
  - `exchange_timestamp`: `str | None`
  - `order_timestamp`: `str | None`

---

## S0.4 — U9 Raw 5-Trade Table, ₹20 vs ₹9.69 Explanation & 54-Symbol MIS Leverage

### Raw 5-Trade Round-Trip Component Table (API vs `exec/fees.py`)
```text
OLAELEC    | qty=437 px=36.95   notional=16147.15  | API(tot=28.62 brok=19.38 stt=4.04  exch=1.00 sebi=0.04 stamp=0.48 gst=3.68) | FEES(tot=43.98 brok=32.29 stt=4.04  exch=1.11 sebi=0.03 stamp=0.48 gst=6.02)
IREDA      | qty=120 px=131.37  notional=15764.40  | API(tot=27.91 brok=18.92 stt=3.94  exch=0.96 sebi=0.04 stamp=0.47 gst=3.58) | FEES(tot=42.94 brok=31.53 stt=3.94  exch=1.09 sebi=0.03 stamp=0.47 gst=5.88)
HCLTECH    | qty=89  px=1398.60 notional=124475.40 | API(tot=91.35 brok=40.00 stt=31.12 exch=7.64 sebi=0.24 stamp=3.73 gst=8.62) | FEES(tot=92.48 brok=40.00 stt=31.12 exch=8.59 sebi=0.25 stamp=3.73 gst=8.79)
BANKBARODA | qty=474 px=256.88  notional=121761.12 | API(tot=90.39 brok=40.00 stt=30.44 exch=7.48 sebi=0.24 stamp=3.65 gst=8.58) | FEES(tot=91.49 brok=40.00 stt=30.44 exch=8.40 sebi=0.24 stamp=3.65 gst=8.76)
RELIANCE   | qty=10  px=1369.10 notional=13691.00  | API(tot=24.23 brok=16.42 stt=3.42  exch=0.84 sebi=0.02 stamp=0.41 gst=3.12) | FEES(tot=37.29 brok=27.38 stt=3.42  exch=0.94 sebi=0.03 stamp=0.41 gst=5.10)
```
- **₹20 vs ₹9.69 & percentage branch:** `exec/fees.py:176-177` **does** have a percentage branch for `equity_intraday`: `brokerage_buy = min(20.0, 0.001 * buy_turnover)` and `brokerage_sell = min(20.0, 0.001 * sell_turnover)` (0.1% capped at ₹20/leg). On `OLAELEC` (`notional=16147.15`), `0.001 * 16147.15 = 16.15`/leg (`32.29` round-trip), whereas Upstox's API applies ~0.06%/leg (`₹9.69`/leg, `19.38` round-trip). On larger notionals (`HCLTECH`, `BANKBARODA`), both hit the ₹20/leg (`40.00` round-trip) cap.

### 54-Symbol MIS Leverage (`product="I"`)
- `54-sym MIS leverage (product='I'): count=54, min=5.0000x, median=5.0000x, max=5.0000x`

---

## S0.5 — Portfolio Stream 60s Listen

- Connected to `wss://wsportfolioupdate-api.upstox.com/portfolio-stream-feeder/v2/upstox-developer-api/feeds?update_types=order,position,holding` for 60s.
- Output: `Portfolio stream 60s listen complete: received 0 messages: []`
- Status: **DEFERRED** (live order/position events required to observe `order` / `position` / `holding` message payloads).

---

## S0.6 — Fix `age=None` Crash in Quote Check Command

- Fixed `age_str = f'{age:.1f}s' if age is not None else 'None'` in `docs/reports/macros_phase4i_part2_report.md` and `docs/reports/macros_phase4i_step0_report.md` (commit `bebd34b`).

---

## S0.7 — Image Rebuild & Full Test Suite on HEAD (`36324fb`)

- **Docker image rebuild:** **UNVERIFIED** — Docker Desktop service (`com.docker.service`) is stopped on the host (`failed to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine`).
- **Full pytest suite (`cd macros; python -m pytest --tb=short -rs --no-cov -q`):**
  - **Result:** `746 passed, 27 skipped, 4 warnings in 619.31s (0:10:19)` (0 failed).
  - **All 27 skips by file/line & reason:**
    - `tests/test_data_persistence_and_learner.py:62,144,188,214,243,309,340,375` (8 skips): `PostgreSQL database unavailable in current environment`
    - `tests/test_phase1_data.py:58,64,70,76,82,98,105,111,146` (9 skips): `PostgreSQL database unavailable in current environment`
    - `tests/test_phase1_data.py:134,236` (2 skips): `Redis service unavailable in current environment`
    - `tests/test_phase2_safety.py:43,72,107` (3 skips): `PostgreSQL database unavailable in current environment`
    - `tests/test_phase2_safety.py:172` (1 skip): `Redis unavailable in current environment`
    - `tests/test_phase2_safety.py:292` (1 skip): `Docker container macros-macros-core-1 not accessible for direct env inspection.`
    - `tests/test_phase4h_config_drift.py:100` (1 skip): `Docker container macros-macros-core-1 not accessible: Command '['docker', 'exec', 'macros-macros-core-1', ...]' returned non-zero exit status 1.`
    - `tests/test_phase7_backtest.py:355` (1 skip): `PostgreSQL database unavailable in current environment`
    - `tests/test_phase8_learner.py:247` (1 skip): `PostgreSQL database unavailable in current environment`
  - **Changed 1-skip explanation:** When Docker Desktop is stopped, `test_phase4h_config_drift.py:100` cannot `docker exec macros-macros-core-1` and skips alongside `test_phase2_safety.py:292` (whereas when containers are running, `test_phase4h_config_drift.py` executes and passes).
