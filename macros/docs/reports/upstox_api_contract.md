# Upstox API Contract (Part A — Market Data, Read-Only GETs)

**Date:** 2026-12-01 (IST)  
**Environment:** Live Upstox API (read-only market data GETs only; zero order placement/modify/cancel calls; all tokens and identifiers redacted).

---

## Summary Table

| Endpoint | Method & Path | Auth Type | Static IP Required? | Observed Status | Observed Latency | Market-Hours Only? |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| Historical Candle V3 | `GET /v3/historical-candle/{instrument_key}/{unit}/{interval}/{to_date}/{from_date}` | Bearer Access Token | No | `200` (`400` if range > ~31d) | `49.7ms`–`186.2ms` | No |
| Intraday Candle V3 | `GET /v3/historical-candle/intraday/{instrument_key}/{unit}/{interval}` | Bearer Access Token | No | `200` | `39.3ms`–`58.8ms` | No (returns today's bars) |
| LTP Quotes V3 | `GET /v3/market-quote/ltp?instrument_key=...` | Bearer Access Token | No | `200` (54/54) | `70.6ms` | No |
| OHLC Quotes V3 | `GET /v3/market-quote/ohlc?instrument_key=...&interval={1d\|I1\|I30}` | Bearer Access Token | No | `200` (54/54) | `47.8ms`–`63.4ms` | No |
| Full Market Quotes V3 | `GET /v3/market-quote/quotes?instrument_key=...` | Bearer Access Token | No | `200` (54/54) | `67.4ms` | No |
| Market Data Feed V3 Authorize | `GET /v3/feed/market-data-feed/authorize` | Bearer Access Token | No | `200` | `98.3ms` | Authorize: No; Live ticks: **DEFERRED** (market closed) |
| Instruments Master | `GET https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz` | Public (no auth) | No | `200` (`2,191,619` bytes) | `343.7ms` | No |
| Market Holidays V2 | `GET /v2/market/holidays` | Bearer Access Token | No | `200` | `2941.5ms` | No |
| Market Timings V2 | `GET /v2/market/timings/{date}` | Bearer Access Token | No | `200` | `40.3ms`–`2920.6ms` | No |
| Market Status V2 | `GET /v2/market/status/{exchange}` | Bearer Access Token | No | `200` | `59.1ms` | No |

---

## Detailed Endpoint Contracts

### 1. Historical Candle Data V3
- **Official Doc URL:** `https://upstox.com/developer/api-documentation/v3/get-historical-candle-data`
- **Method & Path:** `GET https://api.upstox.com/v3/historical-candle/{instrument_key}/{unit}/{interval}/{to_date}/{from_date}`
- **Required Headers:** `Accept: application/json`, `Authorization: Bearer <REDACTED>` (`Api-Version` not required)
- **Auth Type:** OAuth2 Access Token (`Bearer`)
- **Static-IP Whitelist:** Does **not** apply (succeeded `200` from non-whitelisted host).
- **Rate Limits (documented):** 50 req/s, 500 req/min, 2000 req/30min.
- **Observed Behavior:**
  - Ordering: **Newest-first** (`2026-11-30T15:29:00+05:30` down to `2026-11-25T09:15:00+05:30`).
  - Timezone offset: `+05:30` (IST).
  - Range limit: `1m` for 31 days (`2026-11-01..2026-12-01`) returned `200` (`7,195` bars); `1m` for 60 days and `5m` for 90 days returned `400` (`UDAPI1148: Invalid date range`).
  - Depth: `2022-01-03..2022-01-10` returned `200` (`2,250` 1m bars, `450` 5m bars); `2021-12-15..2021-12-20` returned `200` with `0` bars (minute history starts Jan 2022).
- **Response Schema:** `{"status": str, "data": {"candles": list[[ts: str, open: float, high: float, low: float, close: float, volume: int, oi: int]]}}`
- **Redacted Sample:**
  ```json
  {"status": "success", "data": {"candles": [["2026-11-30T15:29:00+05:30", 1369.1, 1369.1, 1369.1, 1369.1, 0, 0]]}}
  ```

### 2. Intraday Candle Data V3
- **Official Doc URL:** `https://upstox.com/developer/api-documentation/v3/get-intra-day-candle-data`
- **Method & Path:** `GET https://api.upstox.com/v3/historical-candle/intraday/{instrument_key}/{unit}/{interval}`
- **Required Headers:** `Accept: application/json`, `Authorization: Bearer <REDACTED>`
- **Auth Type:** OAuth2 Access Token (`Bearer`)
- **Static-IP Whitelist:** Does **not** apply.
- **Observed Behavior:** `200` (`39.3ms`–`58.8ms`), `375` 1m bars (`09:15..15:29`) and `75` 5m bars (`09:15..15:25`), newest-first, `+05:30` IST.
- **Redacted Sample:**
  ```json
  {"status": "success", "data": {"candles": [["2026-12-01T15:29:00+05:30", 30.54, 30.62, 30.54, 30.62, 249506, 0]]}}
  ```

### 3. Market Quote V3 (LTP, OHLC, Full Quotes)
- **Official Doc URL:** `https://upstox.com/developer/api-documentation/v3/get-ltp-quotes` (and `/get-ohlc-quotes`, `/get-full-market-quote`)
- **Methods & Paths:**
  - `GET https://api.upstox.com/v3/market-quote/ltp?instrument_key=...`
  - `GET https://api.upstox.com/v3/market-quote/ohlc?instrument_key=...&interval={1d|I1|I30}`
  - `GET https://api.upstox.com/v3/market-quote/quotes?instrument_key=...`
- **Batch Limit:** Up to 500 keys/call; all 54 equity symbols succeeded in 1 call (`47.8ms`–`70.6ms`).
- **Rate Limits (documented):** 50 req/s, 500 req/min, 2000 req/30min.
- **Quote Age Field (Important Discrepancy):**
  - `/v3/market-quote/ltp` does **NOT** include `last_trade_time` or `timestamp` (`last_price`, `instrument_token`, `ltq`, `volume`, `cp` only).
  - `/v3/market-quote/ohlc?interval=I1` includes `live_ohlc.ts` (epoch ms).
  - `/v3/market-quote/quotes` includes both `timestamp` (ISO `+05:30` string, e.g. `2026-12-01T17:12:20.033+05:30`) and `last_trade_time` (epoch ms string, e.g. `1796120953106`). **Use `last_trade_time` from `/v3/market-quote/quotes` for `exec` stale-quote age checks.**
- **Redacted Sample (`/v3/market-quote/ltp`):**
  ```json
  {"status": "success", "data": {"NSE_EQ:NHPC": {"last_price": 80.05, "instrument_token": "NSE_EQ|INE848E01016", "ltq": 2, "volume": 26486511, "cp": 79.47}}}
  ```

### 4. Market Data Feed V3 (WebSocket)
- **Official Doc URL:** `https://upstox.com/developer/api-documentation/v3/get-market-data-feed-authorize`
- **Method & Path:** `GET https://api.upstox.com/v3/feed/market-data-feed/authorize`
- **Observed Status/Latency:** `200`, `98.3ms`.
- **Response Schema:** `{"status": str, "data": {"authorizedRedirectUri": str, "authorized_redirect_uri": str}}`
- **Redacted Sample:**
  ```json
  {"status": "success", "data": {"authorizedRedirectUri": "wss://wsfeeder-api.upstox.com/market-data-feeder/v3/upstox-developer-api/feeds?requestId=<REDACTED>&code=<REDACTED>"}}
  ```
- **Live Tick Stream (5 symbols LTPC):** **DEFERRED** (market closed; run Monday 09:20–15:00 IST).

### 5. Instruments Master (`NSE.json.gz`)
- **Official Doc URL:** `https://upstox.com/developer/api-documentation/instruments`
- **Method & Path:** `GET https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz` (no auth, gzip JSON)
- **Observed:** `200`, `343.7ms`, `2,191,619` bytes, `2,797` `NSE_EQ` `EQ` instruments.
- **Discrepancy:** `tick_size` in `NSE.json.gz` is in **paise** (`1.0` = ₹0.01, `5.0` = ₹0.05, `10.0` = ₹0.10, `50.0` = ₹0.50, `100.0` = ₹1.00), not rupees. Also 3 universe symbols (`TATAMOTORS` -> `TMPV`, `IOCL` -> `IOC`, `GMRINFRA` -> `GMRAIRPORT`) use updated `trading_symbol`s in `NSE.json.gz` while matching ISINs.

### 6. Market Holidays, Timings, and Status V2
- **Official Doc URLs:** `https://upstox.com/developer/api-documentation/get-market-holidays`, `/get-market-timings`, `/get-market-status`
- **Methods & Paths:**
  - `GET https://api.upstox.com/v2/market/holidays` (`200`, `2941.5ms`)
  - `GET https://api.upstox.com/v2/market/timings/{YYYY-MM-DD}` (`200`, `40.3ms`–`2920.6ms`)
  - `GET https://api.upstox.com/v2/market/status/{exchange}` (`200`, `59.1ms`)
- **Redacted Samples:**
  - `2026-11-08` (Sunday Muhurat): `NSE` present with 70-min window (`start_time=1794127800000`, `end_time=1794132000000`).
  - `2026-11-10` (Holiday): `NSE` absent from `data`.
  - `2026-12-01` (Regular): `NSE` `start_time=1796096700000` (09:15 IST), `end_time=1796119200000` (15:30 IST).
  - `status/NSE`: `{"status": "success", "data": {"exchange": "NSE", "status": "CLOSING_END", "last_updated": 1796121000017}}`
