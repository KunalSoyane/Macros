"""
login/upstox_ip_updater.py — Automated Upstox Developer Static IP Slot Manager.

Handles SEBI Static IP Compliance:
1. Upstox enforces that API orders originate from whitelisted Static IPs.
2. Portal (account.upstox.com/developer/apps/static-ips) provides 2 slots:
   - Primary IP (Slot 1)
   - Secondary IP (Slot 2) — Backup
3. Upstox rule: Each slot can only be updated once every 7 days (once a week).
4. Automated Trigger Conditions:
   - Scheduled: Every Monday morning (pre-market check).
   - Reactive: On IP error / mismatch (when current public IP differs from whitelisted IP).
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from dotenv import set_key

from config import settings
from core.data.db import get_db_session
from core.data.models import AuditLog
from login.ip_guard import (
    IP_FREEZE_REDIS_KEY,
    get_current_public_ip,
)

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
UPSTOX_STATIC_IPS_URL = "https://account.upstox.com/developer/apps/static-ips"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE_PATH = PROJECT_ROOT / ".env"
LAST_IP_CHECK_FILE = PROJECT_ROOT / "last_ip_update.flag"


def is_monday() -> bool:
    """Return True if today is Monday in IST timezone."""
    now_ist = datetime.now(IST)
    return now_ist.weekday() == 0  # 0 = Monday


def parse_upstox_date(text: str) -> datetime | None:
    """
    Parse 'Last updated: DD/MM/YYYY' into a timezone-aware datetime.
    Upstox portal formats dates as DD/MM/YYYY.
    """
    match = re.search(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", text)
    if not match:
        return None
    day, month, year = match.groups()
    try:
        return datetime(int(year), int(month), int(day), tzinfo=IST)
    except ValueError:
        return None


def can_slot_be_updated(last_updated: datetime | None, now: datetime | None = None) -> bool:
    """
    Return True if slot was never updated or at least 7 days have elapsed.
    """
    if last_updated is None:
        return True
    current = now or datetime.now(IST)
    elapsed = current - last_updated
    return elapsed.total_seconds() >= (7 * 24 * 3600)


def should_trigger_ip_check(force: bool = False) -> tuple[bool, str]:
    """
    Determine whether Upstox IP verification or update should be performed:
    1. If force is True -> Run immediately.
    2. If today is Monday and hasn't run yet today -> Run weekly check.
    3. If current public IP does not match UPSTOX_WHITELISTED_IP -> Run IP recovery.
    """
    if force:
        return True, "force_flag_set"

    today_str = datetime.now(IST).strftime("%Y-%m-%d")

    # Check 1: Is current public IP different from effective whitelisted IP (Redis -> .env)?
    from login.ip_guard import get_effective_whitelisted_ip
    from login.upstox_login import get_redis_client

    whitelisted = get_effective_whitelisted_ip(get_redis_client())
    if whitelisted and whitelisted not in ("0.0.0.0", "127.0.0.1", ""):
        try:
            current_ip = get_current_public_ip()
            if current_ip != whitelisted:
                return True, f"ip_mismatch_detected (current={current_ip}, whitelisted={whitelisted})"
        except Exception as exc:
            logger.debug("Could not verify public IP in trigger check: %s", exc)

    # Check 2: Is it Monday and not checked yet today?
    if is_monday():
        if LAST_IP_CHECK_FILE.exists():
            try:
                content = LAST_IP_CHECK_FILE.read_text(encoding="utf-8").strip()
                if content == today_str:
                    return False, "already_checked_this_monday"
            except Exception:
                pass
        return True, "monday_scheduled_weekly_check"

    return False, "no_trigger_conditions_met"


def update_upstox_static_ips_with_driver(
    driver: Any,
    new_ip: str | None = None,
    redis_client: Any = None,
) -> dict[str, Any]:
    """
    Automate Upstox portal IP update using an authenticated Selenium session.
    Inspects Primary IP and Secondary IP slots, honors the 7-day restriction,
    and updates the earliest unlocked slot.
    """
    from selenium.webdriver.common.by import By
    from selenium.webdriver.common.keys import Keys
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait

    target_ip = new_ip or get_current_public_ip()
    logger.info("Starting Upstox Static IP slot check for target IP: %s", target_ip)

    # Navigate to Static IPs page
    driver.get(UPSTOX_STATIC_IPS_URL)
    wait = WebDriverWait(driver, 20)

    # Wait for page heading or input fields to appear
    try:
        wait.until(EC.presence_of_element_located((By.XPATH, "//*[contains(text(), 'Static IPs')]")))
    except Exception:
        logger.warning("Header 'Static IPs' not found immediately; continuing...")

    time.sleep(2)

    # Locate inputs
    inputs = driver.find_elements(By.CSS_SELECTOR, "input[type='text'], input:not([type='hidden']):not([type='submit'])")
    if len(inputs) < 2:
        inputs = driver.find_elements(By.TAG_NAME, "input")

    if len(inputs) < 2:
        raise RuntimeError(f"Expected at least 2 IP input slots on {UPSTOX_STATIC_IPS_URL}, found {len(inputs)}")

    primary_input = inputs[0]
    secondary_input = inputs[1]

    primary_val = (primary_input.get_attribute("value") or "").strip()
    secondary_val = (secondary_input.get_attribute("value") or "").strip()

    logger.info("Current Upstox portal slots: Primary='%s', Secondary='%s'", primary_val, secondary_val)

    # Check if target IP is already whitelisted in either slot
    if target_ip in (primary_val, secondary_val):
        logger.info("✅ Current IP %s is ALREADY configured in Upstox portal (Primary=%s, Secondary=%s).", target_ip, primary_val, secondary_val)
        _sync_local_ip_config(target_ip, redis_client)
        _record_ip_audit(action="ip_verified_already_active", slot="existing", ip=target_ip, status="SUCCESS")
        return {
            "status": "already_active",
            "active_ip": target_ip,
            "primary": primary_val,
            "secondary": secondary_val,
        }

    # Inspect "Last updated: DD/MM/YYYY" labels on the page
    page_text = driver.find_element(By.TAG_NAME, "body").text
    dates_found = re.findall(r"Last updated:?\s*(\d{1,2}[/.-]\d{1,2}[/.-]\d{4})", page_text, re.IGNORECASE)

    now_ist = datetime.now(IST)
    primary_date = parse_upstox_date(dates_found[0]) if len(dates_found) > 0 else None
    secondary_date = parse_upstox_date(dates_found[1]) if len(dates_found) > 1 else None

    primary_can_update = can_slot_be_updated(primary_date, now=now_ist)
    secondary_can_update = can_slot_be_updated(secondary_date, now=now_ist)

    logger.info(
        "Slot status: Primary (last=%s, can_update=%s), Secondary (last=%s, can_update=%s)",
        primary_date.strftime("%d/%m/%Y") if primary_date else "Never",
        primary_can_update,
        secondary_date.strftime("%d/%m/%Y") if secondary_date else "Never",
        secondary_can_update,
    )

    chosen_slot: str | None = None
    chosen_input = None

    # Decision Matrix:
    # Prefer Primary IP if available; otherwise use Secondary backup slot
    if primary_can_update:
        chosen_slot = "Primary IP"
        chosen_input = primary_input
    elif secondary_can_update:
        chosen_slot = "Secondary IP"
        chosen_input = secondary_input
    else:
        # Both slots are currently locked by Upstox 7-day rule!
        p_unlock = (primary_date + timedelta(days=7)).strftime("%d/%m/%Y") if primary_date else "Unknown"
        s_unlock = (secondary_date + timedelta(days=7)).strftime("%d/%m/%Y") if secondary_date else "Unknown"
        err_msg = (
            f"❌ Upstox 7-Day Restriction Active: Both IP slots are locked. "
            f"Primary unlocks on {p_unlock}, Secondary unlocks on {s_unlock}. "
            f"Cannot update IP to {target_ip} right now."
        )
        logger.error(err_msg)
        _record_ip_audit(action="ip_update_rate_limited", slot="both", ip=target_ip, status="FAILED", reason=err_msg)
        return {
            "status": "rate_limited",
            "error": err_msg,
            "primary_unlock": p_unlock,
            "secondary_unlock": s_unlock,
        }

    # Update chosen slot
    logger.info("Updating %s with new IP: %s", chosen_slot, target_ip)
    chosen_input.click()
    chosen_input.send_keys(Keys.CONTROL + "a")
    chosen_input.send_keys(Keys.BACKSPACE)
    chosen_input.send_keys(target_ip)

    # Locate and click "Save" button
    save_btn = None
    try:
        save_btn = driver.find_element(By.XPATH, "//button[contains(normalize-space(), 'Save')]")
    except Exception:
        save_btn = driver.find_element(By.CSS_SELECTOR, "button[type='submit']")

    if not save_btn:
        raise RuntimeError("Save button could not be located on Upstox Static IPs page.")

    save_btn.click()
    logger.info("Clicked 'Save' button. Waiting for Upstox portal confirmation...")
    time.sleep(3)

    # Sync local environment and clear any freeze
    _sync_local_ip_config(target_ip, redis_client)
    _record_ip_audit(action="ip_updated_successfully", slot=chosen_slot, ip=target_ip, status="SUCCESS")

    # Mark flag
    try:
        LAST_IP_CHECK_FILE.write_text(datetime.now(IST).strftime("%Y-%m-%d"), encoding="utf-8")
    except Exception:
        pass

    logger.info("✅ Successfully updated Upstox %s to %s and synchronized local config.", chosen_slot, target_ip)
    return {
        "status": "updated",
        "slot": chosen_slot,
        "new_ip": target_ip,
    }


def _sync_local_ip_config(new_ip: str, redis_client: Any = None) -> None:
    """Update writable Redis config, .env file, and clear Redis freeze flag."""
    if redis_client is not None:
        try:
            redis_client.set("macros:config:upstox_whitelisted_ip", new_ip)
            logger.info("Stored effective UPSTOX_WHITELISTED_IP in Redis: %s", new_ip)
        except Exception as exc:
            logger.warning("Failed to store effective IP in Redis: %s", exc)

    # Update .env (no object.__setattr__ mutation; readers use get_effective_whitelisted_ip(redis))
    try:
        set_key(str(ENV_FILE_PATH), "UPSTOX_WHITELISTED_IP", new_ip)
        logger.info("Updated UPSTOX_WHITELISTED_IP=%s in %s", new_ip, ENV_FILE_PATH)
    except Exception as exc:
        logger.warning("Could not persist new IP to .env: %s", exc)

    # Clear Redis IP freeze
    if redis_client is not None:
        try:
            redis_client.delete(IP_FREEZE_REDIS_KEY)
            logger.info("Cleared Redis IP freeze key %s", IP_FREEZE_REDIS_KEY)
        except Exception as exc:
            logger.warning("Failed to clear Redis freeze: %s", exc)


def _record_ip_audit(action: str, slot: str, ip: str, status: str, reason: str = "") -> None:
    """Record IP management actions in PostgreSQL audit_log table."""
    try:
        with get_db_session() as session:
            session.add(
                AuditLog(
                    actor="upstox_ip_updater",
                    action=action,
                    payload={"slot": slot, "ip": ip, "reason": reason},
                    status=status,
                )
            )
    except Exception as exc:
        logger.debug("Could not record IP audit log: %s", exc)


def run_standalone_ip_update(force: bool = False) -> None:
    """CLI / cron entrypoint to run IP update using Selenium."""
    from utils.logging_filter import configure_logging_redaction

    configure_logging_redaction(service_name="upstox-ip")

    should_run, reason = should_trigger_ip_check(force=force)
    if not should_run:
        logger.info("Skipping Upstox IP check (%s).", reason)
        return

    logger.info("Triggering Upstox IP check/update (reason=%s)...", reason)

    # Perform automated login with Selenium to access authenticated portal
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.chrome.service import Service
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support import expected_conditions as EC
    from selenium.webdriver.support.ui import WebDriverWait
    import pyotp

    api_key = settings.UPSTOX_API_KEY.get_secret_value()
    mobile = settings.UPSTOX_MOBILE.get_secret_value()
    pin = settings.UPSTOX_PIN.get_secret_value()
    totp_secret = settings.UPSTOX_TOTP_SECRET.get_secret_value()

    if not mobile or not pin or not totp_secret:
        logger.error("Cannot perform automated IP update: UPSTOX credentials missing in .env.")
        return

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
        except Exception:
            service = None

    driver = webdriver.Chrome(service=service, options=options) if service else webdriver.Chrome(options=options)
    try:
        # Log into Upstox
        auth_url = f"https://api.upstox.com/v2/login/authorization/dialog?response_type=code&client_id={api_key}&redirect_uri=http://127.0.0.1"
        driver.get(auth_url)
        wait = WebDriverWait(driver, 15)

        # 1. Mobile
        mobile_input = wait.until(EC.presence_of_element_located((By.ID, "mobileNum")))
        mobile_input.clear()
        mobile_input.send_keys(mobile)
        driver.find_element(By.ID, "getOtp").click()
        time.sleep(2)

        # 2. TOTP
        totp_code = pyotp.TOTP(totp_secret).now()
        otp_input = wait.until(EC.presence_of_element_located((By.ID, "otpNum")))
        otp_input.clear()
        otp_input.send_keys(totp_code)
        driver.find_element(By.ID, "continueBtn").click()
        time.sleep(2)

        # 3. PIN
        pin_input = wait.until(EC.presence_of_element_located((By.ID, "pinCode")))
        pin_input.clear()
        pin_input.send_keys(pin)
        driver.find_element(By.ID, "pinContinueBtn").click()
        time.sleep(3)

        # Authenticated! Now update Static IPs
        result = update_upstox_static_ips_with_driver(driver)
        print(f"\nResult: {result}")
    finally:
        driver.quit()


if __name__ == "__main__":
    force_run = "--force" in sys.argv
    run_standalone_ip_update(force=force_run)
