"""
utils/logging_filter.py — P0 Secret redaction filter and logging configuration.

Enforces zero leakage of credentials, tokens, and webhook secrets across all services:
- Redacts Discord webhook tokens.
- Redacts all SecretStr and sensitive environment variables from settings.
- Redacts bearer tokens and database credentials in connection strings.
- Mutes noisy HTTP client loggers (httpx, httpcore) to WARNING.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from typing import Any, TextIO

from pydantic import SecretStr

from config import settings

logger = logging.getLogger(__name__)

# Pattern for Discord webhook URLs (redacting the token component after webhook ID)
DISCORD_WEBHOOK_PATTERN = re.compile(
    r"(https?://(?:canary\.|ptb\.)?discord(?:app)?\.com/api/webhooks/\d+/)[A-Za-z0-9_\-]+",
    re.IGNORECASE,
)

# Pattern for Authorization Bearer tokens
BEARER_PATTERN = re.compile(
    r"(bearer\s+)[a-zA-Z0-9_\-\.]{10,}",
    re.IGNORECASE,
)

# Pattern for database passwords in URLs (e.g., postgresql://user:pass@host:5432/db)
DB_URL_PASSWORD_PATTERN = re.compile(
    r"(://[^:/@]+:)[^@]+(@)",
)


class SecretRedactionFilter(logging.Filter):
    """
    Logging filter that intercepts all log records and redacts:
    - Webhook URLs and tokens
    - Settings secrets (SecretStr values and sensitive env vars)
    - Bearer tokens
    - Passwords in database URLs
    """

    def __init__(self, name: str = "") -> None:
        super().__init__(name)
        self._secrets: list[str] = self._collect_secrets()

    @staticmethod
    def _collect_secrets() -> list[str]:
        """Collect all known secret values from settings to scrub."""
        secrets: set[str] = set()

        for field_name in type(settings).model_fields:
            val = getattr(settings, field_name, None)
            if isinstance(val, SecretStr):
                secret_str = val.get_secret_value()
                if secret_str and len(secret_str) >= 4 and not secret_str.startswith("macros:"):
                    secrets.add(secret_str)
            elif isinstance(val, str):
                if val.startswith("macros:"):
                    continue
                sensitive_terms = ("API_KEY", "SIGNING_KEY", "SECRET_KEY", "PRIVATE_KEY", "SECRET", "PASSWORD", "TOKEN", "HASH")
                if any(k in field_name.upper() for k in sensitive_terms):
                    if val and len(val) >= 6:
                        secrets.add(val)

        # Sort secrets longest-first to prevent partial substring collisions
        return sorted(secrets, key=len, reverse=True)

    def redact(self, text: str) -> str:
        """Apply all redaction rules to text."""
        if not text:
            return text

        # 1. Redact Discord webhook URLs
        text = DISCORD_WEBHOOK_PATTERN.sub(r"\1***REDACTED***", text)

        # 2. Redact Bearer tokens
        text = BEARER_PATTERN.sub(r"\1***REDACTED***", text)

        # 3. Redact DB connection passwords
        text = DB_URL_PASSWORD_PATTERN.sub(r"\1***REDACTED***\2", text)

        # 4. Redact literal known secrets
        for secret_val in self._secrets:
            if secret_val in text:
                text = text.replace(secret_val, "***REDACTED***")

        return text

    def filter(self, record: logging.LogRecord) -> bool:
        """Sanitize message in place before it is emitted by any handler."""
        try:
            raw_msg = record.getMessage()
            redacted_msg = self.redact(raw_msg)
            record.msg = redacted_msg
            record.args = ()
        except Exception as exc:
            # Fallback defensively if formatting or redaction fails
            logger.debug("Failed to redact log record: %s", exc)
        return True


class JSONFormatter(logging.Formatter):
    """
    Format log records as valid JSON lines using json.dumps to guarantee
    safe quoting, escaping, and structured parsing by Loki, ELK, and jq.
    """

    def __init__(self, service_name: str = "core", datefmt: str | None = None) -> None:
        super().__init__(datefmt=datefmt)
        self.service_name = service_name

    def format(self, record: logging.LogRecord) -> str:
        # Resolve message with arguments (SecretRedactionFilter will have already redacted)
        msg = record.getMessage()

        # Build timestamp consistent with ISO or asctime
        ts = self.formatTime(record, self.datefmt)

        svc = getattr(record, "svc", None) or self.service_name

        log_entry: dict[str, Any] = {
            "ts": ts,
            "lvl": record.levelname,
            "svc": svc,
            "msg": msg,
        }

        # Include symbol field if present on record (e.g., via extra={"symbol": "RELIANCE"})
        symbol = getattr(record, "symbol", None)
        if symbol:
            log_entry["symbol"] = str(symbol)

        if record.exc_info:
            log_entry["exc_info"] = self.formatException(record.exc_info)

        return json.dumps(log_entry, ensure_ascii=False)


def configure_logging_redaction(
    stream: TextIO | None = None,
    service_name: str = "core",
    level: int = logging.INFO,
) -> None:
    """
    Configure root logging with SecretRedactionFilter, JSONFormatter, and mute httpx/httpcore loggers.
    """
    out_stream = stream or sys.stdout

    # Mute third-party HTTP transport logging to WARNING
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    # Ensure uvicorn access logs propagate cleanly to JSONFormatter
    for logger_name in ("uvicorn", "uvicorn.access", "uvicorn.error"):
        u_log = logging.getLogger(logger_name)
        u_log.handlers = []
        u_log.propagate = True

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    redaction_filter = SecretRedactionFilter()
    formatter = JSONFormatter(service_name=service_name)

    # Check if root logger already has a stream handler writing to this stream
    handler_found = False
    for h in root_logger.handlers:
        h.addFilter(redaction_filter)
        if isinstance(h, logging.StreamHandler) and getattr(h, "stream", None) == out_stream:
            h.setFormatter(formatter)
            handler_found = True

    if not handler_found:
        handler = logging.StreamHandler(out_stream)
        handler.setFormatter(formatter)
        handler.addFilter(redaction_filter)
        root_logger.addHandler(handler)
