"""
core/data/upstox_client.py — Unified, hardened Upstox API client (Tier U7, U10, U11).

Shared across core, exec, and login services. Provides:
  - Explicit timeouts, bounded retries with exponential backoff + jitter
  - Explicit 429 handling honoring Retry-After (capped at 5s)
  - Circuit breaker (fail fast after consecutive 5xx/network failures)
  - Request-ID (UUID4) structured logging (never logs tokens or secrets)
  - IP-not-whitelisted error mapping -> UpstoxIPNotWhitelistedError + Redis freeze flag
  - Production-order host guard (MACROS_ENV != 'live' blocks api.upstox.com order calls)
  - Pydantic v2 response validation (fails closed with UpstoxSchemaError on drift)
"""
from __future__ import annotations

import logging
import random
import re
import time
import uuid
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from config import settings
from login.upstox_login import UPSTOX_TOKEN_REDIS_KEY, get_redis_client

logger = logging.getLogger(__name__)

UPSTOX_PROD_BASE = "https://api.upstox.com"
UPSTOX_SANDBOX_BASE = "https://api-sandbox.upstox.com"
IP_FREEZE_REDIS_KEY = "macros:freeze:ip_mismatch"

TModel = TypeVar("TModel", bound=BaseModel)


class UpstoxError(Exception):
    """Base error for UpstoxClient."""


class UpstoxAuthError(UpstoxError):
    """401/403 authentication failure."""

    def __init__(self, status_code: int, message: str = "") -> None:
        self.status_code = status_code
        super().__init__(f"Upstox auth error {status_code}: {message}")


class UpstoxIPNotWhitelistedError(UpstoxError):
    """Upstox rejected request because client IP is not whitelisted."""

    def __init__(self, status_code: int, error_code: str, message: str) -> None:
        self.status_code = status_code
        self.error_code = error_code
        super().__init__(f"IP not whitelisted ({status_code} {error_code}): {message}")


class UpstoxUnreachableError(UpstoxError):
    """Network/timeout talking to Upstox."""


class UpstoxCircuitOpenError(UpstoxError):
    """Circuit breaker is open after repeated upstream failures."""


class UpstoxSchemaError(UpstoxError):
    """Response JSON failed Pydantic schema validation (fail closed on drift)."""


class ProductionOrderBlockedError(UpstoxError):
    """Raised when a non-live environment attempts to call production order endpoints."""


# ── Pydantic Response Schemas ────────────────────────────────────────────────

class _StrictBase(BaseModel):
    model_config = ConfigDict(extra="ignore")


class FundsV3Cash(_StrictBase):
    opening_balance: float = 0.0
    added_today: float = 0.0
    withdrawn_today: float = 0.0
    amount_from_stock_sale: float = 0.0
    unpaid_charges: float = 0.0


class FundsV3CashAvailable(_StrictBase):
    total: float
    cash: FundsV3Cash
    margin_used: dict[str, Any] = Field(default_factory=dict)


class FundsV3AvailableToTrade(_StrictBase):
    total: float
    cash_available_to_trade: FundsV3CashAvailable
    pledge_available_to_trade: dict[str, Any] = Field(default_factory=dict)


class FundsAndMarginV3Data(_StrictBase):
    available_to_trade: FundsV3AvailableToTrade
    unavailable_to_trade: dict[str, Any] = Field(default_factory=dict)


class FundsAndMarginV3Response(_StrictBase):
    status: str
    data: FundsAndMarginV3Data


class PositionEntry(_StrictBase):
    exchange: str
    trading_symbol: str
    instrument_token: str
    product: str
    quantity: int
    last_price: float = 0.0
    pnl: float = 0.0


class PositionsV2Response(_StrictBase):
    status: str
    data: list[PositionEntry]


class OrderEntry(_StrictBase):
    order_id: str
    trading_symbol: str
    status: str
    transaction_type: str
    quantity: int
    price: float = 0.0
    average_price: float = 0.0
    tag: str | None = None


class OrderBookV2Response(_StrictBase):
    status: str
    data: list[OrderEntry]


class TradeEntry(_StrictBase):
    trade_id: str
    order_id: str
    trading_symbol: str
    transaction_type: str
    quantity: int
    average_price: float
    exchange_timestamp: str | None = None
    order_timestamp: str | None = None


def parse_upstox_trade_timestamp(raw: str) -> datetime:
    """Parse Upstox trades-for-day timestamp ('03-Aug-2017 15:03:42' or 'YYYY-MM-DD HH:MM:SS'); assume IST if naive."""
    from datetime import datetime, timedelta, timezone

    ist = timezone(timedelta(hours=5, minutes=30))
    s = raw.strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=ist)
        except ValueError:
            continue
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=ist)


class TradesDayV2Response(_StrictBase):
    status: str
    data: list[TradeEntry]


class OrderActionData(_StrictBase):
    order_id: str


class OrderActionV2Response(_StrictBase):
    status: str
    data: OrderActionData


class CandlesPayload(_StrictBase):
    candles: list[list[Any]]


class CandlesV2Response(_StrictBase):
    status: str | None = None
    data: CandlesPayload


class CircuitBreaker:
    """Simple consecutive-failure circuit breaker."""

    def __init__(self, failure_threshold: int = 5, cooldown_sec: float = 30.0) -> None:
        self.failure_threshold = failure_threshold
        self.cooldown_sec = cooldown_sec
        self.consecutive_failures = 0
        self.opened_at: float | None = None

    def allow_request(self) -> bool:
        if self.opened_at is None:
            return True
        if time.monotonic() - self.opened_at >= self.cooldown_sec:
            self.opened_at = None
            self.consecutive_failures = 0
            return True
        return False

    def record_success(self) -> None:
        self.consecutive_failures = 0
        self.opened_at = None

    def record_failure(self) -> None:
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.failure_threshold:
            self.opened_at = time.monotonic()


def assert_order_host_allowed(base_url: str, macros_env: str | None = None) -> None:
    """
    Guard: when MACROS_ENV != 'live' (e.g. 'paper'), ONLY the Upstox sandbox host
    (https://api-sandbox.upstox.com) is permitted for order endpoints.
    """
    env = (macros_env if macros_env is not None else getattr(settings, "MACROS_ENV", "paper")).lower()
    norm = base_url.rstrip("/").lower()
    if env != "live" and norm != UPSTOX_SANDBOX_BASE:
        raise ProductionOrderBlockedError(
            f"Blocked order call to '{base_url}' in MACROS_ENV='{env}'; "
            f"only sandbox '{UPSTOX_SANDBOX_BASE}' is allowed when not live."
        )


def _detect_ip_whitelist_error(status_code: int, body_text: str) -> tuple[str, str] | None:
    """Return (error_code, message) if response indicates IP not whitelisted."""
    lower = (body_text or "").lower()
    ip_markers = ("ip", "whitelist", "not whitelisted", "udapi100500", "udapi100068")
    if status_code in (400, 403) and any(m in lower for m in ("whitelist", "not whitelisted", "ip address")):
        code = "IP_NOT_WHITELISTED"
        m = re.search(r'"errorCode"\s*:\s*"([^"]+)"', body_text or "")
        if m:
            code = m.group(1)
        return code, (body_text or "")[:200]
    return None


class UpstoxClient:
    """Unified hardened Upstox REST client with Pydantic validation and circuit breaker."""

    def __init__(
        self,
        redis_client: Any = None,
        base_url: str = UPSTOX_PROD_BASE,
        timeout: float = 10.0,
        max_attempts: int = 3,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self.redis_client = redis_client if redis_client is not None else get_redis_client()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_attempts = max_attempts
        self.breaker = circuit_breaker or CircuitBreaker()

    def get_access_token(self) -> str | None:
        token = None
        if self.redis_client:
            try:
                token = self.redis_client.get(UPSTOX_TOKEN_REDIS_KEY)
                if isinstance(token, bytes):
                    token = token.decode("utf-8")
            except Exception:
                token = None
        return token

    def _trigger_ip_freeze(self, reason: str) -> None:
        if self.redis_client:
            try:
                self.redis_client.set(IP_FREEZE_REDIS_KEY, "FROZEN_IP_MISMATCH", ex=86400)
            except Exception as exc:
                logger.warning("Failed setting %s in Redis: %s", IP_FREEZE_REDIS_KEY, exc)
        logger.error("IP not whitelisted — triggered freeze %s: %s", IP_FREEZE_REDIS_KEY, reason)

    def request_json(
        self,
        method: str,
        path: str,
        token: str | None = None,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        schema: type[TModel] | None = None,
        is_order: bool = False,
    ) -> Any:
        if is_order:
            assert_order_host_allowed(self.base_url)

        if not self.breaker.allow_request():
            raise UpstoxCircuitOpenError(f"Circuit open for {self.base_url}{path}")

        req_id = str(uuid.uuid4())
        tok = token or self.get_access_token()
        req_headers = {
            "Accept": "application/json",
            "X-Request-ID": req_id,
            **(headers or {}),
        }
        if tok and not tok.startswith("paper_"):
            req_headers["Authorization"] = f"Bearer {tok}"

        url = f"{self.base_url}{path}"
        last_exc: Exception | None = None

        for attempt in range(self.max_attempts):
            try:
                logger.debug("Upstox %s %s req_id=%s attempt=%d/%d", method, path, req_id, attempt + 1, self.max_attempts)
                with httpx.Client(timeout=self.timeout) as client:
                    resp = client.request(method, url, headers=req_headers, params=params, json=json_body)

                ip_err = _detect_ip_whitelist_error(resp.status_code, resp.text)
                if ip_err is not None:
                    self._trigger_ip_freeze(ip_err[1])
                    raise UpstoxIPNotWhitelistedError(resp.status_code, ip_err[0], ip_err[1])

                if resp.status_code in (401, 403):
                    raise UpstoxAuthError(resp.status_code, resp.text[:200])

                if resp.status_code == 429 or 500 <= resp.status_code < 600:
                    self.breaker.record_failure()
                    if attempt < self.max_attempts - 1:
                        ra = resp.headers.get("Retry-After")
                        try:
                            delay = min(5.0, max(0.1, float(ra))) if ra else (0.5 * (2**attempt) + random.uniform(0, 0.25))
                        except ValueError:
                            delay = 0.5 * (2**attempt) + random.uniform(0, 0.25)
                        logger.warning(
                            "Upstox %s %s HTTP %d req_id=%s attempt=%d/%d retrying in %.2fs",
                            method, path, resp.status_code, req_id, attempt + 1, self.max_attempts, delay,
                        )
                        time.sleep(delay)
                        continue
                    raise UpstoxUnreachableError(f"HTTP {resp.status_code} req_id={req_id}")

                resp.raise_for_status()
                self.breaker.record_success()
                payload = resp.json()
                if schema is not None:
                    try:
                        return schema.model_validate(payload)
                    except ValidationError as verr:
                        raise UpstoxSchemaError(f"Schema drift on {path} req_id={req_id}: {verr}") from verr
                return payload

            except (UpstoxAuthError, UpstoxIPNotWhitelistedError, UpstoxSchemaError, ProductionOrderBlockedError):
                raise
            except (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError) as exc:
                last_exc = exc
                self.breaker.record_failure()
                if attempt < self.max_attempts - 1:
                    delay = 0.5 * (2**attempt) + random.uniform(0, 0.25)
                    time.sleep(delay)
                    continue
                raise UpstoxUnreachableError(f"{exc} req_id={req_id}") from exc

        raise UpstoxUnreachableError(f"{last_exc} req_id={req_id}")

    # ── Account Read-Only (U7) ───────────────────────────────────────────────
    def get_funds_and_margin_v3(self, token: str | None = None) -> FundsAndMarginV3Response:
        return self.request_json(
            "GET",
            "/v3/user/get-funds-and-margin",
            token=token,
            headers={"Api-Version": "3.0"},
            schema=FundsAndMarginV3Response,
        )

    def get_short_term_positions(self, token: str | None = None) -> PositionsV2Response:
        return self.request_json("GET", "/v2/portfolio/short-term-positions", token=token, schema=PositionsV2Response)

    def get_order_book(self, token: str | None = None, is_sandbox: bool = False) -> OrderBookV2Response:
        return self.request_json("GET", "/v2/order/retrieve-all", token=token, schema=OrderBookV2Response, is_order=is_sandbox)

    def get_trades_for_day(self, token: str | None = None) -> TradesDayV2Response:
        return self.request_json("GET", "/v2/order/trades/get-trades-for-day", token=token, schema=TradesDayV2Response)

    # ── Order Plumbing (U10, Sandbox-Guarded) ────────────────────────────────
    def place_order(self, payload: dict[str, Any], token: str | None = None) -> OrderActionV2Response:
        return self.request_json(
            "POST", "/v2/order/place", token=token,
            headers={"Content-Type": "application/json"},
            json_body=payload, schema=OrderActionV2Response, is_order=True,
        )

    def modify_order(self, payload: dict[str, Any], token: str | None = None) -> OrderActionV2Response:
        return self.request_json(
            "PUT", "/v2/order/modify", token=token,
            headers={"Content-Type": "application/json"},
            json_body=payload, schema=OrderActionV2Response, is_order=True,
        )

    def cancel_order(self, order_id: str, token: str | None = None) -> OrderActionV2Response:
        return self.request_json(
            "DELETE", "/v2/order/cancel", token=token,
            params={"order_id": order_id}, schema=OrderActionV2Response, is_order=True,
        )

    def raw_get_with_retry(
        self,
        url: str,
        headers: dict[str, str],
        symbol: str,
        max_attempts: int = 3,
        timeout: float = 10.0,
        http_client_cls: Any = None,
        sleep_fn: Any = None,
        redact_fn: Any = None,
        meta_store: dict[str, dict[str, Any]] | None = None,
        auth_exc_cls: type[Exception] | None = None,
        unreach_exc_cls: type[Exception] | None = None,
    ) -> httpx.Response:
        """Bounded GET with circuit-breaker, IP-mismatch freeze detection, and per-symbol meta."""
        if not self.breaker.allow_request():
            raise UpstoxCircuitOpenError(f"Circuit open for {url}")

        client_cls = http_client_cls or httpx.Client
        sleeper = sleep_fn or time.sleep
        redactor = redact_fn or (lambda b, limit=200: (b or "")[:limit])
        auth_cls = auth_exc_cls or UpstoxAuthError
        unreach_cls = unreach_exc_cls or UpstoxUnreachableError
        endpoint = url.split("?")[0]
        last_exc: Exception | None = None

        for attempt in range(max_attempts):
            try:
                with client_cls(timeout=timeout) as client:
                    resp = client.get(url, headers=headers)
                if meta_store is not None:
                    meta_store[symbol] = {
                        "endpoint": endpoint,
                        "http_status": resp.status_code,
                        "body_prefix": redactor(resp.text, 200),
                        "attempt": attempt + 1,
                    }
                ip_err = _detect_ip_whitelist_error(resp.status_code, resp.text)
                if ip_err is not None:
                    self._trigger_ip_freeze(ip_err[1])
                    raise UpstoxIPNotWhitelistedError(resp.status_code, ip_err[0], ip_err[1])
                if resp.status_code in (401, 403):
                    if auth_exc_cls is not None:
                        raise auth_cls(resp.status_code, symbol)
                    raise UpstoxAuthError(resp.status_code, resp.text[:200])
                if resp.status_code == 429 or 500 <= resp.status_code < 600:
                    self.breaker.record_failure()
                    if attempt < max_attempts - 1:
                        retry_after = resp.headers.get("Retry-After")
                        try:
                            delay = min(5.0, max(0.1, float(retry_after))) if retry_after else (0.5 * (2**attempt))
                        except ValueError:
                            delay = 0.5 * (2**attempt)
                        logger.warning(
                            "Upstox HTTP %d for %s (attempt %d/%d) — retrying in %.2fs",
                            resp.status_code, symbol, attempt + 1, max_attempts, delay,
                        )
                        sleeper(delay)
                        continue
                self.breaker.record_success()
                return resp
            except (UpstoxIPNotWhitelistedError, UpstoxAuthError):
                raise
            except Exception as exc:
                if auth_exc_cls is not None and isinstance(exc, auth_exc_cls):
                    raise
                if unreach_exc_cls is not None and isinstance(exc, unreach_exc_cls):
                    raise
                if not isinstance(exc, (httpx.ConnectError, httpx.TimeoutException, httpx.NetworkError)):
                    raise
                last_exc = exc
                self.breaker.record_failure()
                if meta_store is not None:
                    meta_store[symbol] = {
                        "endpoint": endpoint,
                        "http_status": "NET_ERR",
                        "body_prefix": redactor(str(exc), 200),
                        "attempt": attempt + 1,
                    }
                if attempt < max_attempts - 1:
                    delay = 0.5 * (2**attempt)
                    logger.warning(
                        "Upstox network error for %s (attempt %d/%d): %s — retrying in %.2fs",
                        symbol, attempt + 1, max_attempts, exc, delay,
                    )
                    sleeper(delay)
                    continue
                if unreach_exc_cls is not None:
                    raise unreach_cls(symbol, str(exc)) from exc
                raise UpstoxUnreachableError(str(exc)) from exc

        if unreach_exc_cls is not None:
            raise unreach_cls(symbol, str(last_exc or "exhausted retries"))
        raise UpstoxUnreachableError(str(last_exc or "exhausted retries"))
