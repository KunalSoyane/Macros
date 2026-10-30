"""
dashboard/auth.py — Authentication, Argon2id verification, session cookies, and security gates.

Enforces Phase 6 Security Gates:
  - Unauthenticated requests to protected routes return 401 (API) or redirect to /login.
  - 5 consecutive wrong passwords trigger an immediate 15-minute lockout.
  - Session cookie flags: HttpOnly, SameSite=Strict.
  - CSRF protection on all state-changing requests (missing CSRF returns 403).
  - Step-up authentication on sensitive controls (panic, resume).
"""

from __future__ import annotations

import hmac
import logging
import secrets
import time
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import HTTPException, Request, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from config import settings

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "macros_session"
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 900  # 15 minutes


class LoginRateLimiter:
    """
    In-memory / Redis-backed brute-force defense tracker.
    Blocks client for 15 minutes after 5 consecutive failed attempts.
    """

    def __init__(
        self, max_attempts: int = MAX_FAILED_ATTEMPTS, lockout_sec: int = LOCKOUT_SECONDS
    ) -> None:
        self.max_attempts = max_attempts
        self.lockout_sec = lockout_sec
        # Map: ip -> {"failures": int, "locked_until": float}
        self._records: dict[str, dict[str, Any]] = {}

    def is_locked(self, client_ip: str) -> tuple[bool, int]:
        """Check if client_ip is currently locked out."""
        rec = self._records.get(client_ip)
        if not rec:
            return False, 0

        now = time.time()
        locked_until = rec.get("locked_until", 0.0)
        if now < locked_until:
            remaining = int(locked_until - now)
            return True, remaining

        # Lockout expired
        if locked_until > 0:
            del self._records[client_ip]

        return False, 0

    def record_failure(self, client_ip: str) -> int:
        """Record an invalid password attempt; locks out on 5th failure."""
        rec = self._records.setdefault(client_ip, {"failures": 0, "locked_until": 0.0})
        rec["failures"] += 1

        if rec["failures"] >= self.max_attempts:
            rec["locked_until"] = time.time() + self.lockout_sec
            logger.warning(
                "Security Gate: IP %s exceeded %d failed login attempts; locked out for %d s",
                client_ip,
                self.max_attempts,
                self.lockout_sec,
            )

        return int(rec["failures"])

    def record_success(self, client_ip: str) -> None:
        """Clear failed attempts upon successful login."""
        self._records.pop(client_ip, None)

    def reset_all(self) -> None:
        self._records.clear()


# Global tracker singleton
login_limiter = LoginRateLimiter()
hasher = PasswordHasher()


def get_session_serializer() -> URLSafeTimedSerializer:
    secret = settings.SESSION_SECRET.get_secret_value() or "macros_dev_fallback_secret_32bytes_long"
    return URLSafeTimedSerializer(secret_key=secret, salt="macros-dashboard-session")


def verify_password(plain_password: str) -> bool:
    """Verify password against DASHBOARD_PASSWORD_HASH."""
    stored_hash = settings.DASHBOARD_PASSWORD_HASH.get_secret_value()
    if not stored_hash:
        logger.error("DASHBOARD_PASSWORD_HASH is empty; cannot authenticate")
        return False

    if stored_hash.startswith("$$"):
        stored_hash = stored_hash.replace("$$", "$")

    try:
        return hasher.verify(stored_hash, plain_password)
    except (VerifyMismatchError, Exception) as exc:
        logger.debug("Password verification failed: %s", exc)
        return False


def create_session_token(username: str = "owner") -> str:
    """Create a signed session token."""
    serializer = get_session_serializer()
    payload = {
        "user": username,
        "created_at": time.time(),
        "csrf_secret": secrets.token_hex(16),
    }
    return serializer.dumps(payload)


def decode_session_token(token: str, max_age: int = 86400) -> dict[str, Any] | None:
    """Decode and verify session token signature and expiry (default: 24h)."""
    serializer = get_session_serializer()
    try:
        data = serializer.loads(token, max_age=max_age)
        return data if isinstance(data, dict) else None
    except (SignatureExpired, BadSignature, Exception):
        return None


def generate_csrf_token(session_data: dict[str, Any]) -> str:
    """Generate a HMAC-backed CSRF token tied to the user's session."""
    secret = settings.SESSION_SECRET.get_secret_value() or "macros_csrf_secret"
    csrf_secret = session_data.get("csrf_secret", "")
    return hmac.new(secret.encode(), csrf_secret.encode(), "sha256").hexdigest()


def validate_csrf_token(session_data: dict[str, Any], provided_token: str | None) -> bool:
    """Validate that provided_token matches the expected CSRF token."""
    if not provided_token:
        return False
    expected = generate_csrf_token(session_data)
    return hmac.compare_digest(expected, provided_token.strip())


async def require_auth(request: Request) -> dict[str, Any]:
    """
    FastAPI dependency enforcing authentication on protected routes.
    Returns session dict on success.
    Raises 401 for /api/* routes or redirects to /login for HTML routes.
    """
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    session = decode_session_token(cookie_token) if cookie_token else None

    if session:
        return session

    # Check if request is for API or HTML
    path = request.url.path
    if path.startswith("/api/") or "application/json" in request.headers.get("accept", ""):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )

    raise HTTPException(
        status_code=status.HTTP_303_SEE_OTHER,
        headers={"Location": "/login"},
    )


async def require_csrf(request: Request, session: dict[str, Any]) -> None:
    """
    Validate CSRF token on state-changing methods (POST, PUT, DELETE, PATCH).
    Reads from 'X-CSRF-Token' header or JSON/Form body.
    """
    if request.method not in ("POST", "PUT", "DELETE", "PATCH"):
        return

    # Check header first
    token = request.headers.get("X-CSRF-Token")

    # If not in header, attempt to check form data or query
    if not token and request.headers.get("content-type") == "application/x-www-form-urlencoded":
        form = await request.form()
        token = str(form.get("csrf_token", ""))

    if not validate_csrf_token(session, token):
        logger.warning("Security Gate: Missing or invalid CSRF token on %s", request.url.path)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF verification failed",
        )


def verify_step_up(password: str) -> bool:
    """
    Step-up verification for high-risk actions (panic, resume).
    Re-verifies the owner's master password.
    """
    return verify_password(password)
