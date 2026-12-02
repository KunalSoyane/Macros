# Macros Phase 4i Part 2 Audit Report (Pre-U7 + Tier U Part B)

**Date:** 2026-12-02 (IST)  
**Branch:** `live-readiness`  
**Mode:** Paper only (`MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false`)  
**Note:** Executed at 15:59–16:18 IST (NSE market closed). Market-hours probes (`c`) are **DEFERRED**; live sandbox order calls (`U10`) are **UNVERIFIED** due to missing `UPSTOX_SANDBOX_TOKEN` in `.env` (contract + guard + mutation + idempotency verified via tests).

---

## Pre-U7 Items (a–f)

| Item | Finding | Status | Raw Output (Summary) |
| :--- | :--- | :--- | :--- |
| **(a) Rebuild & labels** | Rebuilt all 8 `core` profile images from `HEAD` (`557843960ccc9f592f5fcb423f25b6870add019d`) and force-recreated. `8/8` `build.git-sha` labels match `HEAD`; `367/367` MD5 checks match `HEAD` 100%; `EXECUTION MODE: PAPER` in `core` & `exec`; `validate_required_startup_env OK` in all 8 services. | **CONFIRMED** | `HEAD: 557843960ccc9f592f5fcb423f25b6870add019d`; `8/8` labels match; `ALL 367 (container, file) MD5 CHECKS MATCHED HEAD 100%!` |
| **(b) Full test suite** | Full suite on `5578439`: `7 failed, 727 passed, 26 skipped, 4 warnings in 674.93s`. All 7 failures (`test_learner_main_lifecycle` + 6 `test_startup_refusal_*`) were missing `REDIS_URL, REDIS_PASSWORD, START_CAPITAL_INR, DAILY_LOSS_LIMIT_INR, EQUITY_FLOOR_INR` in `os.environ` after reverting `conftest.py`. Fixed in `macros/tests/conftest.py` (with `10000/1000/8000` defaults) and re-ran `test_learner_service.py` + `test_startup_refusal.py`: `11 passed in 11.95s`. 26 skips: Postgres (22), Redis (3), Docker container env (1). | **CONFIRMED** | Initial: `7 failed, 727 passed, 26 skipped`; After `conftest.py` fix: `11 passed in 11.95s` |
| **(c) S0.3 & S0.6 runnable commands** | Market closed (`15:59 IST`). Exact `docker cp` commands for `probe_s03_market_hours_feed.py` and S0.6 54-symbol quote check documented below. | **DEFERRED** (market closed) | Exact `docker cp` + `docker exec` commands provided below |
| **(d) Quote freshness rule** | Replaced rule: primary freshness = **last 1m candle timestamp**; secondary = **`last_trade_time`**; **`quote.timestamp` ignored** (API response wall-clock time). Recorded in `upstox_api_contract.md`. | **CONFIRMED** | Updated in `macros/docs/reports/upstox_api_contract.md` |
| **(e) `check_exit_order_idempotency`** | Tested `UpstoxLiveBroker.check_exit_order_idempotency` against redacted `order_book_v2.json` fixture containing an `"open"` (accepted, unacknowledged fill) exit order (`status="open"`, `fill_price=0.0`); live sandbox HTTP call blocked on missing `UPSTOX_SANDBOX_TOKEN`. | **CONFIRMED** (fixture/unit); **UNVERIFIED** (live sandbox) | `test_u10_check_exit_order_idempotency_accepted_but_unacknowledged PASSED` |
| **(f) Zero-vol 1m bars -> ATR & vol-ratio** | `atr()` (`core/analysis/indicators.py:46`) runs on `5m` resampled bars: a single zero-volume flat 1m bar has 0 effect if any other 1m bar in the 5m bucket trades; only an all-zero-volume 5m bar (`TR=0`) pulls Wilder's ATR down by `1/14`. `volume_ratio_20` is only used by `gap_and_go` & `orb` (both disabled in `PAPER`; `compute_snapshot()` leaves default `1.0`). | **CONFIRMED** | `atr()` on 5m bars; `volume_ratio_20` only in disabled `gap_and_go`/`orb` |

---

## Tier U Part B (U7–U12)

| Item | Finding | Status | Raw Output (Summary) |
| :--- | :--- | :--- | :--- |
| **U7. Account endpoints** | Probed `/v3/user/get-funds-and-margin` (`Api-Version: 3.0`, `200`, `91.4–155.5ms`), `/v2/portfolio/short-term-positions` (`200`, `[]`), `/v2/order/retrieve-all` (`200`, `[]`), `/v2/order/trades/get-trades-for-day` (`200`, `[]`). Host IP was whitelisted so live call returned `200`; added `_detect_ip_whitelist_error` in `core/data/upstox_client.py` mapping `400/403` IP errors to `UpstoxIPNotWhitelistedError` + `macros:freeze:ip_mismatch` Redis freeze (`test_u7_ip_not_whitelisted_maps_error_and_sets_freeze_key PASSED`). | **CONFIRMED** | `FUNDS_V3: 200 (91.4ms)`; `POSITIONS/ORDERS/TRADES: 200 ([])`; IP freeze test `PASSED` |
| **U8. Portfolio Stream Feed** | Confirmed `/v2/feed/portfolio-stream-feed/authorize?update_types=order,position,holding` (`200`, `63.8–89.4ms`) -> `wss://wsportfolioupdate-api.upstox.com/portfolio-stream-feeder/v2/upstox-developer-api/feeds`. Connected cleanly (`WS_CONNECTED=True`), `WS_MSGS=[]` over 2s — requires an active order/position/holding event to emit frames. | **CONFIRMED** | `PORTFOLIO_AUTH: 200 (63.8ms)`; `WS_CONNECTED=True`; `WS_MSGS=[]` |
| **U9. Charges & MIS margin** | Compared `/v2/charges/brokerage` for 5 replay trades against `exec/fees.py`: on ₹124k `HCLTECH` trade, `brokerage=20.00`, `stt=31.12`, `sebi=0.12`, `stamp=0.00` match exactly, while NSE txn fee (`3.82` vs `4.30`) & GST (`4.31` vs `4.40`) make `exec/fees.py` slightly conservative (`59.93` vs `59.37`); on smaller ₹16k trades `exec/fees.py` assumes ₹20/leg vs Upstox `₹9.69` (conservative, kept unchanged). Across all `54/54` symbols on `/v2/charges/margin`, **0 symbols** have real MIS leverage `< 5.0x`. | **CONFIRMED** | `HCLTECH: API=59.37 vs LOCAL=59.93`; `54/54` symbols real MIS leverage `>= 5.0x` (`0` below `5.0x`) |
| **U10. Sandbox plumbing & guard** | `UPSTOX_SANDBOX_TOKEN` is absent from `macros/.env`, so live sandbox HTTP place/modify/cancel is **UNVERIFIED**. Implemented `assert_order_host_allowed` + `UpstoxClient.place_order/modify_order/cancel_order` (`core/data/upstox_client.py`): in `MACROS_ENV=paper`, `api.upstox.com` raises `ProductionOrderBlockedError` before any HTTP call; only `https://api-sandbox.upstox.com` is allowed. Added mutation test + sandbox replay test. | **CONFIRMED** (guard + mutation + unit); **UNVERIFIED** (live sandbox HTTP) | `test_u10_paper_mode_blocks_prod_order_host_and_allows_only_sandbox PASSED`; `test_u10_mutation_kill_paper_order_host_guard PASSED` |
| **U11. Hardened `UpstoxClient`** | Built `UpstoxClient` (`core/data/upstox_client.py`) with `timeout`, bounded retries + exponential backoff + jitter, `429 Retry-After`, `CircuitBreaker`, `X-Request-ID` logging, and strict Pydantic v2 schema validation (`UpstoxSchemaError` on drift). Added redacted fixtures (`macros/tests/fixtures/upstox/`), contract tests (`test_upstox_client_contract.py`: `6 passed`), and read-only live smoke script (`macros/scripts/upstox_live_smoke.py`: `LIVE_SMOKE_OK`). | **CONFIRMED** | `test_upstox_client_contract.py: 6 passed in 1.36s`; `LIVE_SMOKE_OK: funds_status=success positions=0 orders=0 trades=0` |
| **U12. Token model (report only)** | See Token Model section below: daily Access Token (`Selenium+TOTP` in `upstox-token-refresh` at 08:30 IST, required for orders & account calls), Analytics Token (1-year read-only `GET`, not configured), Sandbox Token (~30d, not configured), and `ip-cron` weekly Monday 08:30 IST IP update (1x/week Upstox limit; invalidates existing access tokens). | **CONFIRMED** | `UPSTOX_ACCESS_TOKEN` present (`len=315`); `UPSTOX_SANDBOX_TOKEN` & `UPSTOX_ANALYTICS_TOKEN` absent |

---

## Runnable `docker cp` Commands for S0.3 & S0.6 (Market Hours 09:20–15:00 IST)

```bash
# S0.3 (copy script into core container since scripts/ is excluded from image)
docker cp macros/scripts/probe_s03_market_hours_feed.py macros-macros-core-1:/tmp/probe_s03_market_hours_feed.py
docker exec -e PYTHONPATH=/app macros-macros-core-1 python /tmp/probe_s03_market_hours_feed.py

# S0.6 (54-symbol market-hours quote last_trade_time vs 1m candle timestamp)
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
    print(f'{s:12s} | ltt={ltt_dt.isoformat() if ltt_dt else None} | ltt_age={age_str} | last_1m={c[0][0] if c else None}')
"
```

---

## U12 — Token & IP Whitelist Model

1. **Access Token (`UPSTOX_ACCESS_TOKEN`):** Generated daily at `08:30 IST` by `upstox-token-refresh` (`login/token_cron.py` via Selenium + TOTP), stored in Redis (`upstox:access_token`) with EOD TTL, and read by `core`, `exec`, `dashboard`, and `login`. Required for order placement/modify/cancel and account endpoints. At daily expiry (midnight/03:30 IST), API calls return `401`, triggering `MarketDataAuthError` / `BrokerAuthError` (fail-closed) until `token-cron` refreshes.
2. **Analytics Token:** Read-only (`GET` only), valid **1 year**, requires **no static IP** for market data, and only 1 active per account. Using an Analytics Token for market data + read-only account `GET`s **would** remove the daily Selenium login dependency from `PAPER` mode (leaving `upstox-token-refresh` needed only for `LIVE` order placement). Not configured yet (`UPSTOX_ANALYTICS_TOKEN` absent).
3. **Sandbox Token:** ~30-day validity, used exclusively against `https://api-sandbox.upstox.com` for order plumbing tests (`U10`). Not configured in `.env`.
4. **IP Whitelist (`ip-cron` & Upstox Rules):** `upstox-ip-cron` (`login/ip_cron.py`) runs weekly on Monday at `08:30 IST` (`--force`), calling `upstox_ip_updater.py` via Selenium. Per Upstox docs: static IP is **required** for User/Orders/Portfolio/GTT/P&L APIs and **not required** for Market Data/Historical/Quotes/Charges/Margin/WebSockets; static IP can only be updated **once per calendar week**, and updating it invalidates existing standard access tokens.
