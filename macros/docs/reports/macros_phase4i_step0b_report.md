# Macros Phase 4i — STEP 0b Report

- **Branch:** `live-readiness`
- **Paper Mode Verified:** `MACROS_ENV=paper`, `LIVE_TRADING_ARMED=false`, `LIVE_PHASE_L_CONFIRMED=false` across all 8 compose services.

---

## B1 — Fees (`/v2/charges/brokerage` MIS BUY & SELL Separate Probe)

### Derived Rule & `exec/fees.py` Fix (`233eceb`)
- **Brokerage:** `0.06%` (`0.0006 * turnover`) per leg, capped at **₹20.00** per leg (`min(20.0, 0.0006 * turnover)`). Cap binds at `20.0 / 0.0006 = ₹33,333.33` notional (previously `fees.py` used `0.1%` capped at ₹20, binding at ₹20,000).
- **Exchange Transaction Charge (NSE):** `0.00307%` (`0.0000307 * turnover`) per side (previously `0.00345%`, ~12.4% high).
- **SEBI Turnover Charge:** `0.0001%` (`₹10/crore = 0.000001 * turnover`) per side — already matched Upstox API.
- **STT / Stamp / GST:** `0.025%` sell-side STT, `0.003%` buy-side stamp, `18%` GST on `(brokerage + exchange + sebi)` — all matched Upstox API.
- **Fixtures & Tests:** Added 14 parametrized redacted `/v2/charges/brokerage` MIS fixture assertions in `tests/test_cost_model.py` (`OLAELEC`, `BANKBARODA`, `RELIANCE` across 5k, 10k, 20k, 33k, 40k, 60k, 124k; all 30 tests in `test_cost_model.py` + `test_regression_suite.py` passed).

### Before vs After Cost-Gate & 25k Fee Drag (`scripts/run_phase4h_replay.py` on `macros_test`)
- **10k (Default Limits):**
  - Cost-gate rejections: BEFORE `22,338` (`18/22,356` pass) -> AFTER `22,338` (`18/22,356` pass)
  - Trades / Fees / Net / Expectancy: BEFORE `N=4, Fees=168.21, Net=-983.73, Exp=-1.256R` -> AFTER `N=4, Fees=109.45, Net=-925.93, Exp=-1.181R`
- **25k (Scaled Limits):**
  - Cost-gate rejections: BEFORE `0` (`14,472/14,472` pass) -> AFTER `0` (`14,472/14,472` pass)
  - Trades / Fees / Net / Expectancy: BEFORE `N=99, Fees=9031.30 (₹91.23/trade ≈ 0.182R/trade), Net=-5687.48, Exp=-0.101R` -> AFTER `N=99, Fees=8926.29 (₹90.16/trade ≈ 0.180R/trade), Net=-5571.54, Exp=-0.099R`

---

## B2 — Leverage (`POST /v2/charges/margin`, `product="I"`)

- **54/54 Universe Symbols:** All 54 equity symbols in `DEFAULT_ACTIVE_INSTRUMENTS` returned exact `5.0000x` (`notional / required_margin = 5.0000x`; `min=5.0000x, median=5.0000x, max=5.0000x`) directly from Upstox `/v2/charges/margin`.
- **3 Symbols × 3 Quantities (small ~2k, medium ~25k, large ~125k):** `RELIANCE`, `OLAELEC`, `JPPOWER` all returned exact `5.0000x` across all 9 probes.
- **Real vs Clipped:** `5.0000x` is **real** from Upstox's margin API (SEBI 20% peak margin = 5x MIS). In code (`core/analysis/pipeline.py:209` -> `core/analysis/screener.py:97,253`), `settings.MAX_LEVERAGE` (`5.0`) only acts as a buying-power cap (`available_cash * max_leverage`), not an API response clipper.

---

## B3 — IP Whitelist & Freeze Key

- **Egress vs Upstox `/v2/user/ip` (last octet masked):**
  - `egress=103.121.240.xxx`, `primary=103.121.240.xxx`, `secondary=103.121.240.xxx`
  - `match_primary=False`, `match_secondary=True`
- **Paper Redis:** `GET macros:freeze:ip_mismatch` -> `''` (empty/unset); `GET macros:config:upstox_whitelisted_ip` -> `'103.121.240.xxx'`
- **`login/ip_guard.py`:** `get_effective_whitelisted_ip` reads `macros:config:upstox_whitelisted_ip` from Redis first, falling back to `settings.UPSTOX_WHITELISTED_IP`. `.env` `UPSTOX_WHITELISTED_IP` did NOT start with a single quote (`starts_with_quote=False`).
- **"Market data needs no static IP":** **UNPROVEN** — only observed from a whitelisted host (`match_secondary=True`).

---

## B4 — Trades-for-Day Timestamps (`upstox-python-sdk`)

- Installed `upstox-python-sdk` in throwaway venv `C:\tmp\b4_sdk_venv`.
- `TradeData.swagger_types`: `{'exchange': 'str', 'product': 'str', 'tradingsymbol': 'str', 'trading_symbol': 'str', 'instrument_token': 'str', 'order_type': 'str', 'transaction_type': 'str', 'quantity': 'int', 'exchange_order_id': 'str', 'order_id': 'str', 'exchange_timestamp': 'str', 'average_price': 'float', 'trade_id': 'str', 'order_ref_id': 'str', 'order_timestamp': 'str'}`.
- Official Upstox v2 docs sample (`"03-Aug-2017 15:03:42"`, `"23-Apr-2021 14:22:06"`) and SDK (`str`) agree: **second-level** timestamp strings (no milliseconds).

---

## B5 — Transport-Level Guard & Core Data Migration (`8f923e0`)

- Patched `httpx.HTTPTransport.handle_request` in `test_b5_transport_guard_blocks_all_order_calls_to_prod_in_paper_mode`: verified `UpstoxClient.place_order`, `modify_order`, `cancel_order`, `UpstoxLiveBroker.execute_order`, `place_exit_order`, `_poll_order_fill`, and `check_exit_order_idempotency` all raise `ProductionOrderBlockedError` in `MACROS_ENV=paper` with `recorded_hosts == []` (`0` requests reaching `api.upstox.com`).
- Migrated `UpstoxDataClient` (`core/data/client_upstox.py`, used by `collector.py`, `session_finalizer.py`, and `core/engine.py`) to route HTTP GETs through `UpstoxClient.raw_get_with_retry` with `CandlesV2Response` (`extra="ignore"`, fails closed on missing/renamed required fields) and preserved `last_fetch_meta` (`status`, `body_prefix`, `attempt`, `endpoint`) in `"Market data feed failed / empty"` warnings. Remaining non-candle data paths: `core/data/feed_v3.py:174` (WS authorize) and `core/data/instruments.py:210` (instrument master CSV).

---

## B6 — Rebuild & Full Test Suite

- Rebuilt all 8 `--profile core` images with `--build-arg GIT_SHA=8f923e07a08e0e983166ad576ad8b5b3cb53912b` and `--force-recreate`.
- All 8 containers report `"build.git-sha":"8f923e07a08e0e983166ad576ad8b5b3cb53912b"`, `validate_required_startup_env OK`, and `EXECUTION MODE: PAPER` (core & exec).
- Containerized suite run (`task-1153` with `macros_test` + Redis db 1): `765 passed, 2 skipped` (`test_phase2_safety.py:292`, `test_phase4h_config_drift.py:100`), 17 failures before `test_sizing.py` & `macros_test` schema/env fixes (addressed in Part 3 Items 13-14).
- Host suite (`task-1168` + `task-1186` after fixing `test_phase2_safety.py:150`): `763 passed` in `task-1168` + `test_phase2_safety.py:150` fixed (`4 passed, 4 skipped`), `25 skipped` (21 Postgres, 4 Redis; 0 Docker skips).
