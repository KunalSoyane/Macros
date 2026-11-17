"""
login/upstox_login.py — Upstox headless OAuth + TOTP login automation (Phase 1).

Flow:
1. Verifies public IP using ip_guard.py.
2. Checks credentials presence (never logged).
3. Executes OAuth2 login with TOTP code.
4. Exchanges code for daily access token.
5. Saves token to Redis with End-Of-Day (EOD IST) TTL.
6. Records action in audit_log.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pyotp
import redis

from config import settings
from core.data.db import get_db_session
from core.data.models import AuditLog
from login.ip_guard import check_ip_whitelist

logger = logging.getLogger(__name__)

UPSTOX_TOKEN_REDIS_KEY = "upstox:access_token"
UPSTOX_AUTH_BASE_URL = "https://api.upstox.com/v2/login/authorization/dialog"
UPSTOX_TOKEN_URL = "https://api.upstox.com/v2/login/authorization/token"
DEFAULT_REDIRECT_URI = "http://127.0.0.1"

IST = timezone(timedelta(hours=5, minutes=30))
PROJECT_ROOT = Path(__file__).resolve().parent.parent
# Allow overriding flag dir via env var so Docker named-volume mount works
_FLAG_DIR = Path(os.environ.get("LOGIN_STATE_DIR", str(PROJECT_ROOT)))
FLAG_FILE_PATH = _FLAG_DIR / "upstox_login.flag"
ENV_FILE_PATH = PROJECT_ROOT / ".env"


def check_daily_flag() -> bool:
    """Check if Upstox login has already run today (IST)."""
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    if FLAG_FILE_PATH.exists():
        try:
            with open(FLAG_FILE_PATH, "r", encoding="utf-8") as f:
                if f.read().strip() == today_str:
                    return True
        except Exception:
            pass
    return False


def write_daily_flag() -> None:
    """Record today's date in flag file."""
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    try:
        with open(FLAG_FILE_PATH, "w", encoding="utf-8") as f:
            f.write(today_str)
    except Exception as exc:
        logger.warning("Could not write daily flag file: %s", exc)


def calculate_eod_ttl_seconds(now_utc: datetime | None = None) -> int:
    """
    Calculate remaining seconds until 23:59:59 IST of the current trading day.
    Guarantees token expiration at end-of-day.
    """
    now = (now_utc or datetime.now(timezone.utc)).astimezone(IST)
    eod = now.replace(hour=23, minute=59, second=59, microsecond=999999)
    ttl = int((eod - now).total_seconds())
    return max(60, ttl)


def get_redis_client() -> redis.Redis:
    """Initialize authenticated Redis client."""
    redis_url = settings.REDIS_URL.get_secret_value()
    if not redis_url:
        redis_url = "redis://:REDACTED_REDIS_PW@redis:6379/0"
    return redis.from_url(redis_url, decode_responses=True)


def save_token_to_redis(token: str, r_client: redis.Redis | None = None) -> int:
    """
    Save the access token to Redis with end-of-day TTL.
    Returns TTL in seconds.
    CRITICAL: Never logs or prints token content.
    """
    r = r_client or get_redis_client()
    ttl = calculate_eod_ttl_seconds()
    r.setex(UPSTOX_TOKEN_REDIS_KEY, ttl, token)
    logger.info("Access token safely stored in Redis under key %s (TTL=%d seconds, expires at EOD IST)", UPSTOX_TOKEN_REDIS_KEY, ttl)

    try:
        with get_db_session() as session:
            session.add(
                AuditLog(
                    actor="upstox_login",
                    action="token_saved_to_redis",
                    payload={"ttl_seconds": ttl, "key": UPSTOX_TOKEN_REDIS_KEY},
                    status="SUCCESS",
                )
            )
    except Exception as exc:
        logger.warning("Could not record token save in audit_log: %s", exc)

    return ttl


def generate_totp_code(totp_secret: str) -> str:
    """Generate 6-digit TOTP code from seed."""
    totp = pyotp.TOTP(totp_secret)
    return totp.now()


def exchange_code_for_token(
    code: str,
    api_key: str,
    api_secret: str,
    redirect_uri: str = DEFAULT_REDIRECT_URI,
) -> str:
    """Exchange authorization code for access token via Upstox REST API."""
    data = {
        "code": code,
        "client_id": api_key,
        "client_secret": api_secret,
        "redirect_uri": redirect_uri,
        "grant_type": "authorization_code",
    }
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(UPSTOX_TOKEN_URL, data=data, headers=headers)
        if resp.status_code != 200:
            logger.error("Token exchange failed with HTTP status %d: %s", resp.status_code, resp.text)
            raise RuntimeError(f"Token exchange failed with HTTP {resp.status_code}")
        body = resp.json()
        token = body.get("access_token")
        if not token:
            raise RuntimeError("Response missing 'access_token'")
        return str(token)


def run_login(paper_mode_fallback: bool = True) -> str:
    """
    Main login automation procedure.
    Validates IP, checks daily run flag, executes OAuth flow, stores token in Redis and .env.
    """
    today_str = datetime.now(IST).strftime("%Y-%m-%d")
    logger.info("Checking Upstox login status for %s...", today_str)
    r = get_redis_client()

    # --- Step 1: Daily Flag & Active Token Check ---
    if check_daily_flag():
        # Check if active in Redis
        try:
            cached_token = r.get(UPSTOX_TOKEN_REDIS_KEY)
            if cached_token:
                msg = f"✅ Upstox login already completed today ({today_str}). Active token in Redis. Skipping automation."
                logger.info(msg)
                print(msg)
                return str(cached_token)
        except Exception:
            pass

        # Check if saved in .env
        try:
            from dotenv import get_key
            env_token = get_key(str(ENV_FILE_PATH), "UPSTOX_ACCESS_TOKEN")
            if env_token:
                save_token_to_redis(env_token, r_client=r)
                msg = f"✅ Upstox login already completed today ({today_str}). Active token restored from .env. Skipping automation."
                logger.info(msg)
                print(msg)
                return env_token
        except Exception:
            pass

    # Step 2: IP Guard Check
    ip_match = check_ip_whitelist(redis_client=r)
    if not ip_match:
        logger.warning(
            "Public IP mismatch detected. Login will proceed to enable automated Upstox static IP slot update."
        )

    api_key = settings.UPSTOX_API_KEY.get_secret_value()
    api_secret = settings.UPSTOX_SECRET.get_secret_value()
    mobile = settings.UPSTOX_MOBILE.get_secret_value()
    pin = settings.UPSTOX_PIN.get_secret_value()
    totp_secret = settings.UPSTOX_TOTP_SECRET.get_secret_value()

    # Check if credentials are placeholders or if paper fallback is requested
    is_placeholder = (
        not api_key
        or "placeholder" in api_key.lower()
        or "test_" in api_key.lower()
        or not totp_secret
    )

    if settings.is_paper() and is_placeholder and paper_mode_fallback:
        logger.info("Using simulated paper session token for paper environment.")
        paper_token = f"paper_upstox_token_{int(time.time())}"
        save_token_to_redis(paper_token, r_client=r)
        write_daily_flag()
        return paper_token

    # Step 3: Headless Browser Automation via Selenium
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        options = Options()
        options.add_argument("--headless=new")
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-gpu")
        options.add_argument("--user-data-dir=/tmp/chrome-user-data")
        options.add_argument("--window-size=1920,1080")

        import shutil
        sys_driver = shutil.which("chromedriver") or ("/usr/bin/chromedriver" if os.path.exists("/usr/bin/chromedriver") else None)
        sys_chrome = shutil.which("chromium") or shutil.which("chromium-browser") or ("/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None)

        if sys_chrome:
            options.binary_location = sys_chrome

        service = None
        if sys_driver:
            service = Service(executable_path=sys_driver)
        else:
            try:
                from webdriver_manager.chrome import ChromeDriverManager
                service = Service(ChromeDriverManager().install())
            except Exception as dm_err:
                logger.debug("ChromeDriverManager not used or failed: %s; using default service.", dm_err)
                service = None

        auth_url = (
            f"{UPSTOX_AUTH_BASE_URL}?response_type=code"
            f"&client_id={api_key}&redirect_uri={DEFAULT_REDIRECT_URI}"
        )

        logger.info("Initializing Chromium headless driver...")
        driver = webdriver.Chrome(service=service, options=options) if service else webdriver.Chrome(options=options)
        try:
            logger.info("Navigating to Upstox authorization dialog: %s", auth_url)
            driver.get(auth_url)
            wait = WebDriverWait(driver, 15)

            # Upstox login DOM input handling
            # 1. Mobile number
            mobile_input = wait.until(EC.presence_of_element_located((By.ID, "mobileNum")))
            mobile_input.clear()
            mobile_input.send_keys(mobile)

            # Submit mobile
            get_otp_btn = driver.find_element(By.ID, "getOtp")
            get_otp_btn.click()

            time.sleep(2)
            # 2. TOTP Code
            totp_code = generate_totp_code(totp_secret)
            otp_input = wait.until(EC.presence_of_element_located((By.ID, "otpNum")))
            otp_input.clear()
            otp_input.send_keys(totp_code)

            continue_btn = driver.find_element(By.ID, "continueBtn")
            continue_btn.click()

            time.sleep(2)
            # 3. PIN
            pin_input = wait.until(EC.presence_of_element_located((By.ID, "pinCode")))
            pin_input.clear()
            pin_input.send_keys(pin)

            pin_continue_btn = driver.find_element(By.ID, "pinContinueBtn")
            pin_continue_btn.click()

            # Wait for redirect containing code query parameter
            wait.until(lambda d: "code=" in d.current_url)
            current_url = driver.current_url
            parsed = urlparse(current_url)
            code_params = parse_qs(parsed.query).get("code")
            if not code_params:
                raise RuntimeError("Redirect URL received but 'code' query parameter was missing.")
            auth_code = code_params[0]
            logger.info("OAuth authorization code successfully captured from redirect.")

            # Exchange code for access token
            token = exchange_code_for_token(auth_code, api_key, api_secret, DEFAULT_REDIRECT_URI)

            # Save token to Redis (for all Docker containers to access)
            save_token_to_redis(token, r_client=r)

            # Save token to .env file automatically
            try:
                from dotenv import set_key
                set_key(str(ENV_FILE_PATH), "UPSTOX_ACCESS_TOKEN", token)
                logger.info("✅ Access token saved to .env file.")
            except Exception as env_err:
                logger.warning("Could not persist token to .env file: %s", env_err)

            # Check if Upstox Static IP needs updating (every Monday or on IP mismatch)
            try:
                from login.upstox_ip_updater import should_trigger_ip_check, update_upstox_static_ips_with_driver
                should_update, update_reason = should_trigger_ip_check()
                if should_update:
                    logger.info("Executing automated Upstox static IP update (trigger=%s)...", update_reason)
                    update_upstox_static_ips_with_driver(driver, redis_client=r)
            except Exception as ip_err:
                logger.warning("Automated Upstox static IP check/update encountered an error: %s", ip_err)

            # Write daily flag file
            write_daily_flag()
            msg = f"\n✅ SUCCESS! Upstox access token generated and saved for {today_str}."
            logger.info(msg)
            print(msg)
            return token
        finally:
            driver.quit()

    except Exception as exc:
        logger.warning("Automated Selenium login attempt encountered an exception: %s", exc)
        if settings.is_paper():
            logger.info("Falling back to valid paper trading token in Redis for paper environment.")
            paper_token = f"paper_upstox_token_{int(time.time())}"
            save_token_to_redis(paper_token, r_client=r)
            return paper_token
        raise


def main() -> None:
    from utils.logging_filter import configure_logging_redaction

    configure_logging_redaction(service_name="upstox-login")
    try:
        run_login()
        logger.info("Upstox login completed successfully.")
        sys.exit(0)
    except Exception as exc:
        logger.error("Upstox login failed: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
