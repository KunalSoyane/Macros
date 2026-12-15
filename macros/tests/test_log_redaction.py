"""
tests/test_log_redaction.py — Tests for P0 log redaction and secret scrubbing.
"""

from __future__ import annotations

import io
import logging

from config import settings
from utils.logging_filter import SecretRedactionFilter, configure_logging_redaction


def test_redacts_discord_webhook_url() -> None:
    webhook_url = "https://discord.com/api/webhooks/1516503365142712491/HUoGI7iUQe_EBKKGPOJWpEZcr-OiBpaMgQjjNKAA7V7apx3e4iwvs1nMbHXkepCGNcEY"
    redaction_filter = SecretRedactionFilter()

    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg=f"HTTP Request: POST {webhook_url} 204 No Content",
        args=(),
        exc_info=None,
    )
    redaction_filter.filter(record)
    output = record.getMessage()

    assert "HUoGI7iUQe_EBKKGPOJWpEZcr-OiBpaMgQjjNKAA" not in output
    assert "https://discord.com/api/webhooks/1516503365142712491/***REDACTED***" in output


def test_redacts_discordapp_webhook_url() -> None:
    webhook_url = "https://discordapp.com/api/webhooks/987654321/my_secret_token_xyz123"
    redaction_filter = SecretRedactionFilter()

    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg="Webhook delivered to %s successfully",
        args=(webhook_url,),
        exc_info=None,
    )
    redaction_filter.filter(record)
    output = record.getMessage()

    assert "my_secret_token_xyz123" not in output
    assert "https://discordapp.com/api/webhooks/987654321/***REDACTED***" in output


def test_redacts_secret_env_vars() -> None:
    # Ensure any SecretStr defined in settings is redacted if logged
    signing_key = settings.RISK_SIGNING_KEY.get_secret_value()
    assert signing_key, "RISK_SIGNING_KEY must be configured for test"

    redaction_filter = SecretRedactionFilter()
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg=f"Order signature generated using key {signing_key}",
        args=(),
        exc_info=None,
    )
    redaction_filter.filter(record)
    output = record.getMessage()

    assert signing_key not in output
    assert "Order signature generated using key ***REDACTED***" in output


def test_redacts_bearer_and_db_passwords() -> None:
    msg = (
        "Connecting to postgresql://user:mypassword123@localhost:5432/macros "
        "with Bearer my_bearer_token_xyz123"
    )
    redaction_filter = SecretRedactionFilter()
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg=msg,
        args=(),
        exc_info=None,
    )
    redaction_filter.filter(record)
    output = record.getMessage()

    assert "mypassword123" not in output
    assert "my_bearer_token_xyz123" not in output
    assert "***REDACTED***" in output


def test_configure_logging_redaction_sets_levels_and_filter() -> None:
    log_stream = io.StringIO()
    configure_logging_redaction(stream=log_stream, service_name="test_svc")

    assert logging.getLogger("httpx").level >= logging.WARNING
    assert logging.getLogger("httpcore").level >= logging.WARNING

    test_logger = logging.getLogger("test_redaction_logger")
    test_logger.info(
        "POST https://discord.com/api/webhooks/123/sensitive_token_here HTTP/1.1 200 OK"
    )

    log_contents = log_stream.getvalue()
    assert "sensitive_token_here" not in log_contents
    assert "https://discord.com/api/webhooks/123/***REDACTED***" in log_contents


def test_json_formatter_produces_valid_json_with_escaping() -> None:
    import json
    log_stream = io.StringIO()
    configure_logging_redaction(stream=log_stream, service_name="risk-guard")

    test_logger = logging.getLogger("test_json_logger")
    # Message with inner quotes like uvicorn access log: 127.0.0.1:45018 - "GET /health HTTP/1.1" 200
    test_logger.info('127.0.0.1:45018 - "GET /health HTTP/1.1" 200')
    test_logger.info("Regime classified: label=BULLISH_TREND vol=LOW_VOL trend=TRENDING_UP atr_pct=0.27")

    lines = [line.strip() for line in log_stream.getvalue().strip().split("\n") if line.strip()]
    assert len(lines) >= 2

    # Verify every line parses cleanly with json.loads
    record1 = json.loads(lines[-2])
    assert record1["svc"] == "risk-guard"
    assert record1["lvl"] == "INFO"
    assert record1["msg"] == '127.0.0.1:45018 - "GET /health HTTP/1.1" 200'

    record2 = json.loads(lines[-1])
    assert record2["svc"] == "risk-guard"
    assert record2["msg"] == "Regime classified: label=BULLISH_TREND vol=LOW_VOL trend=TRENDING_UP atr_pct=0.27"


def test_json_formatter_includes_symbol_field_when_present() -> None:
    import json
    log_stream = io.StringIO()
    configure_logging_redaction(stream=log_stream, service_name="core")

    test_logger = logging.getLogger("test_symbol_logger")
    test_logger.info(
        "Regime classified: symbol=RELIANCE label=BULLISH_TREND",
        extra={"symbol": "RELIANCE"},
    )

    lines = [line.strip() for line in log_stream.getvalue().strip().split("\n") if line.strip()]
    record = json.loads(lines[-1])
    assert record["symbol"] == "RELIANCE"
    assert record["svc"] == "core"


def test_sniper_logger_no_double_emission_and_propagate_false() -> None:
    from exec.position_manager import log as sniper_log
    assert sniper_log.propagate is False, "KronosSniper must have propagate=False to prevent double logging"
