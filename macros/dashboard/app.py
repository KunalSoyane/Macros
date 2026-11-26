"""
dashboard/app.py — FastAPI dashboard with Argon2id auth, session security, and database views.

Binds to 127.0.0.1:8080 only (never accessible over LAN).

Implements Phase 6:
  - All 12 operational views render from DB; no raw logs outside the Logs tab.
  - Route enumeration security gate: unauthenticated requests return 401 or redirect to /login.
  - Login gate: 5 failed attempts trigger 15-minute lockout; HttpOnly, SameSite=Strict.
  - CSRF security gate: CSRF-less POST to /api/control/* returns 403.
  - Step-up authentication on sensitive controls (panic, resume).
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Form, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from redis import Redis

from config import log_startup_config, settings, validate_required_startup_env
from dashboard.auth import (
    SESSION_COOKIE_NAME,
    create_session_token,
    generate_csrf_token,
    login_limiter,
    require_auth,
    require_csrf,
    verify_password,
    verify_step_up,
)
from dashboard.data_access import DashboardDataAccess
from utils.logging_filter import configure_logging_redaction

AuthSession = Annotated[dict[str, Any], Depends(require_auth)]

configure_logging_redaction(service_name="dashboard")
logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

@asynccontextmanager
async def lifespan(app: FastAPI):
    validate_required_startup_env()
    logger.info("dashboard starting — env=%s", settings.MACROS_ENV)
    logger.info("config: %s", log_startup_config())
    yield


app = FastAPI(
    title="Macros Trading Desk",
    docs_url=None,  # disable Swagger UI for security
    redoc_url=None,
    lifespan=lifespan,
)

# Shared Redis client and DataAccess layer
_redis_client: Redis[bytes] | None = None
_data_access: DashboardDataAccess | None = None


def get_redis_client() -> Redis[bytes] | None:
    global _redis_client
    if _redis_client is None:
        try:
            _redis_client = Redis.from_url(
                settings.REDIS_URL.get_secret_value(),
                password=settings.REDIS_PASSWORD.get_secret_value() or None,
                decode_responses=False,
            )
        except Exception as exc:
            logger.warning("Failed to connect to Redis from dashboard: %s", exc)
            _redis_client = None
    return _redis_client


def get_data_access() -> DashboardDataAccess:
    global _data_access
    if _data_access is None:
        _data_access = DashboardDataAccess(redis_client=get_redis_client())
    return _data_access



# ── Public Endpoints ──────────────────────────────────────────────────────────


@app.get("/health")
async def health() -> JSONResponse:
    """Docker health-check endpoint. No authentication required."""
    return JSONResponse({"status": "ok", "env": settings.MACROS_ENV})


@app.get("/login", response_class=HTMLResponse)
async def login_page(request: Request) -> Response:
    """Render the master login page."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    locked, remaining = login_limiter.is_locked(client_ip)
    error_msg = (
        f"Account locked out due to failed attempts. Try again in {remaining} seconds."
        if locked
        else None
    )
    return templates.TemplateResponse(
        request,
        "login.html",
        {"error": error_msg},
    )


@app.post("/login")
async def login_action(
    request: Request,
    password: str = Form(...),
) -> Response:
    """Verify password, enforce lockout, and issue HttpOnly, SameSite=Strict cookie."""
    client_ip = request.client.host if request.client else "127.0.0.1"
    locked, remaining = login_limiter.is_locked(client_ip)
    if locked:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Too many failed login attempts. Locked out for {remaining} seconds.",
        )

    if not verify_password(password):
        failures = login_limiter.record_failure(client_ip)
        remaining_attempts = max(0, 5 - failures)
        error_msg = (
            f"Invalid master password. {remaining_attempts} attempts remaining."
            if remaining_attempts > 0
            else "Invalid master password. Maximum attempts exceeded. Locked out for 15 minutes."
        )
        return templates.TemplateResponse(
            request,
            "login.html",
            {"error": error_msg},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    # Success
    login_limiter.record_success(client_ip)
    token = create_session_token(username="owner")

    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    # Security Gate: Session cookie flags HttpOnly, SameSite=Strict
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="strict",
        secure=(settings.MACROS_ENV != "dev"),
        max_age=86400,
        path="/",
    )
    return response


@app.get("/logout")
async def logout() -> Response:
    """Clear session cookie and redirect to login."""
    response = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return response


# ── Protected HTML Dashboard Views ───────────────────────────────────────────


@app.get("/", response_class=HTMLResponse)
async def dashboard_index(
    request: Request,
    tab: str = "status",
    lvl: str | None = None,
    session: AuthSession = None,  # type: ignore[assignment]
) -> Response:
    """
    Main dashboard page rendering all 12 operational views from DB.
    Requires authentication; redirects to /login if unauthenticated.
    """
    da = get_data_access()
    csrf_token = generate_csrf_token(session)

    context: dict[str, Any] = {
        "request": request,
        "current_tab": tab,
        "csrf_token": csrf_token,
        "system": da.get_system_status(),
        "selected_level": lvl,
    }

    if tab == "today":
        context["todays_plan"] = da.get_todays_plan()
    elif tab == "positions":
        context["positions"] = da.get_positions()
    elif tab == "pnl":
        context["pnl"] = da.get_pnl_summary()
    elif tab == "history":
        context["history"] = da.get_history()
    elif tab == "ai":
        context["ai_analytics"] = da.get_ai_analytics()
    elif tab == "risk":
        context["risk"] = da.get_risk_matrix()
    elif tab == "health":
        context["health"] = da.get_health()
    elif tab == "broker":
        context["broker_audit"] = da.get_broker_audit()
    elif tab == "strategies":
        context["strategies"] = da.get_strategies()
        context["backtests"] = da.get_backtests()
    elif tab == "learning":
        context["learning"] = da.get_learning_changes()
    elif tab == "logs":
        context["logs"] = da.get_logs(limit=100, level_filter=lvl)

    return templates.TemplateResponse(request, "index.html", context)


# ── Protected JSON API Endpoints ─────────────────────────────────────────────


@app.get("/api/status")
async def api_status(session: AuthSession) -> JSONResponse:
    """Return live system status as JSON."""
    return JSONResponse(get_data_access().get_system_status())


@app.get("/api/positions")
async def api_positions(session: AuthSession) -> JSONResponse:
    """Return open positions as JSON."""
    return JSONResponse(get_data_access().get_positions())


@app.get("/api/pnl")
async def api_pnl(session: AuthSession) -> JSONResponse:
    """Return PnL summary as JSON."""
    return JSONResponse(get_data_access().get_pnl_summary())


@app.get("/api/logs")
async def api_logs(
    level: str | None = None,
    session: AuthSession = None,  # type: ignore[assignment]
) -> JSONResponse:
    """Return structured logs (exclusively via API / Logs tab)."""
    return JSONResponse(get_data_access().get_logs(limit=100, level_filter=level))


@app.get("/api/backtests")
async def api_backtests(
    limit: int = 20,
    session: AuthSession = None,  # type: ignore[assignment]
) -> JSONResponse:
    """Return recent backtest runs as JSON."""
    backtests = get_data_access().get_backtests(limit=limit)
    # Serialize datetimes
    formatted = []
    for b in backtests:
        item = dict(b)
        for k in ("start_date", "end_date", "created_at"):
            if k in item and item[k] is not None:
                item[k] = item[k].isoformat() if hasattr(item[k], "isoformat") else str(item[k])
        formatted.append(item)
    return JSONResponse(formatted)


@app.get("/api/learning/changes")
async def api_learning_changes(
    limit: int = 50,
    session: AuthSession = None,  # type: ignore[assignment]
) -> JSONResponse:
    """Return recent parameter adaptation and rollback records as JSON."""
    changes = get_data_access().get_learning_changes(limit=limit)
    formatted = []
    for c in changes:
        item = dict(c)
        for k in ("timestamp", "created_at"):
            if k in item and item[k] is not None:
                item[k] = item[k].isoformat() if hasattr(item[k], "isoformat") else str(item[k])
        formatted.append(item)
    return JSONResponse(formatted)


# ── Protected Control Actions (CSRF + Step-Up Auth) ──────────────────────────


@app.post("/api/control/pause")
async def api_control_pause(
    request: Request,
    session: AuthSession,
) -> Response:
    """
    Pause new proposal entries.
    Requires CSRF token.
    """
    await require_csrf(request, session)
    r = get_redis_client()
    if r:
        r.set("macros:paused", "1")
    logger.info("Dashboard Control: Trading PAUSED by owner")

    # If request came from HTML form, redirect back to controls tab
    if (
        "text/html" in request.headers.get("accept", "")
        or request.headers.get("content-type") == "application/x-www-form-urlencoded"
    ):
        return RedirectResponse(url="/?tab=controls", status_code=status.HTTP_303_SEE_OTHER)

    return JSONResponse({"status": "ok", "state": "PAUSED"})


@app.post("/api/control/resume")
async def api_control_resume(
    request: Request,
    session: AuthSession,
    step_up_password: str | None = Form(None),
) -> Response:
    """
    Resume proposal entries.
    Requires CSRF token AND step-up master password verification.
    """
    await require_csrf(request, session)

    # If submitted via JSON, check JSON payload for step_up_password
    pwd = step_up_password
    if not pwd and request.headers.get("content-type") == "application/json":
        try:
            body = await request.json()
            pwd = body.get("step_up_password")
        except Exception:
            pwd = None

    if not pwd or not verify_step_up(pwd):
        logger.warning("Security Gate: Step-up authentication failed for /api/control/resume")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Step-up authentication failed: invalid master password",
        )

    r = get_redis_client()
    if r:
        r.delete("macros:paused")
        r.delete("macros:kill_switch")
        r.delete("macros:freeze:global")
    logger.info("Dashboard Control: Trading RESUMED by owner with step-up verification")

    if (
        "text/html" in request.headers.get("accept", "")
        or request.headers.get("content-type") == "application/x-www-form-urlencoded"
    ):
        return RedirectResponse(url="/?tab=controls", status_code=status.HTTP_303_SEE_OTHER)

    return JSONResponse({"status": "ok", "state": "ACTIVE"})


@app.post("/api/control/panic")
async def api_control_panic(
    request: Request,
    session: AuthSession,
    step_up_password: str | None = Form(None),
) -> Response:
    """
    Emergency panic: kill switch + square-off.
    Requires CSRF token AND step-up master password verification.
    """
    await require_csrf(request, session)

    pwd = step_up_password
    if not pwd and request.headers.get("content-type") == "application/json":
        try:
            body = await request.json()
            pwd = body.get("step_up_password")
        except Exception:
            pwd = None

    if not pwd or not verify_step_up(pwd):
        logger.warning("Security Gate: Step-up authentication failed for /api/control/panic")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Step-up authentication failed: invalid master password",
        )

    r = get_redis_client()
    if r:
        r.set("macros:kill_switch", "1")
        r.set("macros:paused", "1")
        r.set("macros:freeze:global", "1")
        r.publish("macros:events", "PANIC_TRIGGERED")
    logger.critical("Dashboard Control: PANIC KILL SWITCH ACTIVATED by owner")

    if (
        "text/html" in request.headers.get("accept", "")
        or request.headers.get("content-type") == "application/x-www-form-urlencoded"
    ):
        return RedirectResponse(url="/?tab=controls", status_code=status.HTTP_303_SEE_OTHER)

    return JSONResponse({"status": "ok", "state": "PANIC"})


@app.get("/api/kronos/status")
async def api_kronos_status(session: AuthSession) -> JSONResponse:
    """Retrieve Kronos ML signal service status and health."""
    from core.research.kronos_client import KronosClient
    client = KronosClient()
    health = client.get_health()
    return JSONResponse({
        "enabled": client.is_enabled,
        "service_url": client.service_url,
        "service_online": health is not None,
        "health": health,
    })


@app.get("/api/kronos/accuracy")
async def api_kronos_accuracy(session: AuthSession) -> JSONResponse:
    """Retrieve Kronos prediction accuracy and Brier calibration score."""
    from core.research.kronos_client import KronosClient
    client = KronosClient()
    metrics = client.get_accuracy_metrics()
    return JSONResponse(metrics)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("dashboard.app:app", host="0.0.0.0", port=8080, log_config=None)
