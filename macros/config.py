"""
config.py — Hard caps, bounds, and environment settings for Macros.

Rules:
  - This file is mounted READ-ONLY into every container.
  - The learner has no write path to this file or to .env.
  - Hard caps are loaded once at startup; they are read-only at runtime.
  - PARAM_BOUNDS is a stub; Phase 8 fills in the real bounds.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Enforce Indian Standard Time (IST: UTC+05:30) across all standard loggers
IST = timezone(timedelta(hours=5, minutes=30))


def _ist_converter(*args: Any) -> time.struct_time:
    ts = args[-1] if args and isinstance(args[-1], (int, float)) else time.time()
    return datetime.fromtimestamp(ts, tz=IST).timetuple()


logging.Formatter.converter = _ist_converter


class Settings(BaseSettings):
    """All configuration read from environment variables / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        # Extra fields are forbidden — protects against typo-silencing bugs.
        extra="forbid",
        frozen=True,
    )

    # ── Environment ──────────────────────────────────────────────────────────
    MACROS_ENV: str = Field(
        default="paper",
        description="Runtime environment: dev | paper | live. Defaults to paper.",
    )
    CONFIG_HOST_PATH: str = Field(
        default="./config",
        description="Host path to config mount.",
    )

    # ── Trading Modes ────────────────────────────────────────────────────────
    INTRADAY_ENABLED: bool = Field(
        default=True,
        description="Enable equity MIS intraday trading (leverage up to MAX_LEVERAGE).",
    )
    MULTIDAY_ENABLED: bool = Field(
        default=False,
        description="Enable equity delivery CNC multiday trading (no leverage).",
    )
    CRYPTO_ENABLED: bool = Field(
        default=False,
        description="Enable CoinDCX crypto trading (paper only, leverage up to min(MAX_LEVERAGE, CRYPTO_MAX_LEVERAGE)).",
    )
    CRYPTO_MAX_LEVERAGE: float = Field(
        default=5.0,
        description="Maximum allowed leverage for crypto products.",
    )

    # ── Strategy Flags ───────────────────────────────────────────────────────
    STRATEGY_ORB_ENABLED: bool = Field(
        default=True,
        description="Enable Opening Range Breakout strategy.",
    )
    ORB_MAX_ATR_MULT: float = Field(
        default=3.0,
        description="Max stop distance as multiple of 5m ATR for ORB proposals; rejects proposal beyond cap.",
    )
    STRATEGY_VWAP_PULLBACK_ENABLED: bool = Field(
        default=True,
        description="Enable VWAP Pullback strategy.",
    )
    STRATEGY_GAP_AND_GO_ENABLED: bool = Field(
        default=False,
        description="Enable Gap and Go strategy (disabled: missing real-time volume inputs).",
    )
    STRATEGY_SECTOR_RS_ENABLED: bool = Field(
        default=False,
        description="Enable Sector Relative Strength strategy (disabled: missing sector ETF inputs).",
    )
    STRATEGY_SQUEEZE_BREAKOUT_ENABLED: bool = Field(
        default=False,
        description="Enable Squeeze Breakout strategy (disabled: missing Bollinger/Keltner squeeze inputs).",
    )
    STRATEGY_MEAN_REVERSION_ENABLED: bool = Field(
        default=True,
        description="Enable Mean Reversion strategy.",
    )
    STRATEGY_DONCHIAN_BREAKOUT_ENABLED: bool = Field(
        default=True,
        description="Enable Donchian Breakout strategy.",
    )
    STRATEGY_MOMENTUM_ENABLED: bool = Field(
        default=True,
        description="Enable Momentum strategy.",
    )
    MOMENTUM_BUY_REGIME_GATE: bool = Field(
        default=False,
        description=(
            "Phase 4i Item 8: When True, Momentum BUY requires BULLISH_TREND regime "
            "(symmetric with the SELL regime gate). Default off — do not enable in production."
        ),
    )
    STRATEGY_BREAKOUT_ENABLED: bool = Field(
        default=True,
        description="Enable Breakout strategy.",
    )

    # ── Database ─────────────────────────────────────────────────────────────
    DATABASE_URL: SecretStr = Field(
        default=SecretStr("postgresql+psycopg://macros:macros_dev_pw_2026@postgres:5432/macros"),
        description="PostgreSQL connection string.",
    )
    POSTGRES_PASSWORD: SecretStr = Field(
        default=SecretStr(""),
        description="Postgres password (for compose).",
    )

    # ── Redis ────────────────────────────────────────────────────────────────
    REDIS_URL: SecretStr = Field(
        default=SecretStr("redis://redis:6379/0"),
        description="Redis connection string.",
    )
    REDIS_PASSWORD: SecretStr = Field(
        default=SecretStr(""),
        description="Redis AUTH password.",
    )

    # ── Upstox ───────────────────────────────────────────────────────────────
    UPSTOX_API_KEY: SecretStr = Field(default=SecretStr(""), description="Upstox API key.")
    UPSTOX_SECRET: SecretStr = Field(default=SecretStr(""), description="Upstox API secret.")
    UPSTOX_MOBILE: SecretStr = Field(default=SecretStr(""), description="Registered mobile number.")
    UPSTOX_PIN: SecretStr = Field(default=SecretStr(""), description="Upstox login PIN.")
    UPSTOX_TOTP_SECRET: SecretStr = Field(default=SecretStr(""), description="TOTP seed (base32).")
    UPSTOX_WHITELISTED_IP: str = Field(default="0.0.0.0", description="Upstox-whitelisted static IP.")
    UPSTOX_ACCESS_TOKEN: SecretStr | None = Field(default=None, description="Daily Upstox OAuth access token.")

    # ── CoinDCX ──────────────────────────────────────────────────────────────
    COINDCX_API_KEY: SecretStr = Field(default=SecretStr(""), description="CoinDCX API key.")
    COINDCX_API_SECRET: SecretStr = Field(default=SecretStr(""), description="CoinDCX API secret.")
    COINDCX_TAKER_FEE_PCT: float | None = Field(default=None, description="CoinDCX taker fee % (e.g. 0.2).")
    COINDCX_MAKER_FEE_PCT: float | None = Field(default=None, description="CoinDCX maker fee % (e.g. 0.2).")
    COINDCX_GST_PCT: float | None = Field(default=None, description="GST % on crypto brokerage (e.g. 18.0).")
    COINDCX_TDS_PCT: float | None = Field(default=None, description="TDS % on crypto sell side (e.g. 1.0).")
    COINDCX_FUNDING_PCT: float | None = Field(default=None, description="Funding/interest % per period.")
    COINDCX_SLIPPAGE_PCT: float | None = Field(default=None, description="Crypto slippage % (e.g. 0.05).")

    # ── Crypto / Forex conversion ─────────────────────────────────────────────
    USDINR_RATE: float | None = Field(
        default=None,
        description=(
            "USD to INR conversion rate. Required to enable crypto trading. "
            "Set to None (default) to disable crypto (OPEN ISSUE: USDT notional vs INR equity "
            "in sizing/leverage is unresolved — crypto is disabled by engine guard until this is fixed)."
        ),
    )

    # ── Discord ───────────────────────────────────────────────────────────────
    DISCORD_WEBHOOK_URL: SecretStr = Field(default=SecretStr(""), description="Discord alert webhook.")
    DISCORD_BOT_TOKEN: SecretStr = Field(default=SecretStr(""), description="Discord bot token.")
    DISCORD_OWNER_ID: str = Field(default="", description="Discord user ID of the owner.")

    # ── LLM ──────────────────────────────────────────────────────────────────
    GEMINI_API_KEY: SecretStr = Field(default=SecretStr(""), description="Google Gemini AI Studio key.")
    GROQ_API_KEY: SecretStr = Field(default=SecretStr(""), description="Groq API key (fallback LLM).")
    OPENROUTER_API_KEY: SecretStr = Field(default=SecretStr(""), description="OpenRouter key (fallback LLM).")
    FREELLM_API_KEY: SecretStr = Field(default=SecretStr(""), description="FreeLLM API key.")
    FREELLM_BASE_URL: str = Field(
        default="http://127.0.0.1:3001/v1", description="FreeLLM OpenAI-compatible base URL."
    )
    FREELLM_MODEL: str = Field(
        default="auto", description="FreeLLM model identifier."
    )

    # ── Dashboard / session ───────────────────────────────────────────────────
    DASHBOARD_PASSWORD_HASH: SecretStr = Field(
        default=SecretStr(""), description="argon2id hash of the owner's dashboard password."
    )
    SESSION_SECRET: SecretStr = Field(
        default=SecretStr(""), description="Secret for signing server-side session cookies."
    )

    # ── Order signing & Risk Guard Service ─────────────────────────────────────
    RISK_SIGNING_KEY: SecretStr = Field(
        default=SecretStr(""), description="256-bit HMAC key; only risk-guard reads this."
    )
    RISK_GUARD_URL: str = Field(
        default="http://risk-guard:8000",
        description="Internal URL of the isolated risk-guard evaluation service.",
    )

    # ── Kronos optional ML signal ─────────────────────────────────────────────
    KRONOS_ENABLED: bool = Field(
        default=True, description="Enable optional Kronos ML prediction signal."
    )
    KRONOS_MODEL_ID: str = Field(
        default="NeoQuasar/Kronos-mini", description="HuggingFace model repository ID."
    )
    KRONOS_MODEL_REVISION: str = Field(
        default="v1.0.0", description="Pinned model revision tag or commit hash."
    )
    KRONOS_SERVICE_URL: str = Field(
        default="http://kronos:8001", description="Kronos prediction microservice URL."
    )
    KRONOS_SCORE_INFLUENCE_CAP: float = Field(
        default=0.20,
        description=(
            "Maximum confidence delta the Kronos ML signal can apply per proposal "
            "(±cap, independent of LLM_SCORE_INFLUENCE_CAP=0.20). "
            "Combined maximum shift from base confidence = ±0.35. "
            "Read-only: never modified by the learner."
        ),
    )
    KRONOS_CIRCUIT_FAILURE_THRESHOLD: int = Field(
        default=3,
        description="Consecutive Kronos HTTP failures before tripping circuit breaker.",
    )
    KRONOS_CIRCUIT_COOLDOWN_SEC: float = Field(
        default=300.0,
        description="Cooldown in seconds while Kronos circuit breaker is open (skipping HTTP calls).",
    )
    MAX_DAILY_CANDLE_PCT_CHANGE: float = Field(
        default=0.25,
        description="Maximum allowed high-low range fraction for daily bars with volume > 0 (e.g. 0.25 = 25%).",
    )

    # ─────────────────────────────────────────────────────────────────────────
    # HARD CAPS  (stated by owner or proposed; never modified by the learner)
    # ─────────────────────────────────────────────────────────────────────────

    # Capital and loss limits
    START_CAPITAL_INR: float = Field(
        default=10000.0, description="Initial paper capital in INR (stated)."
    )
    DAILY_LOSS_LIMIT_INR: float = Field(
        default=1000.0,
        description="Freeze new entries when daily loss reaches this (10% of START_CAPITAL_INR: ₹1,000).",
    )
    EQUITY_FLOOR_INR: float = Field(
        default=8000.0,
        description="Freeze new entries when equity falls to this floor (80% of START_CAPITAL_INR: ₹8,000).",
    )

    # Freeze Redis keys
    LOSS_LIMIT_FREEZE_KEY: str = Field(
        default="macros:freeze:kill_switch",
        description="Redis key indicating risk killswitch freeze.",
    )
    DATA_FEED_FREEZE_KEY: str = Field(
        default="macros:freeze:data_feed",
        description="Redis key indicating data feed freeze.",
    )
    GLOBAL_FREEZE_KEY: str = Field(
        default="macros:freeze:global",
        description="Redis key indicating global manual trading freeze.",
    )

    # Leverage and exposure
    MAX_LEVERAGE: float = Field(
        default=5.0, description="Maximum leverage for crypto paper trades (stated)."
    )
    MAX_RISK_PER_TRADE_PCT: float = Field(
        default=2.0,
        description="Max risk % of equity per trade (proposed; confirm with owner).",
    )
    MAX_OPEN_POSITIONS: int = Field(
        default=3,
        description="Max simultaneous open positions (proposed; confirm with owner).",
    )
    SECTOR_RISK_BUDGET_PCT: float = Field(
        default=3.0,
        description="Max correlated same-sector risk % of equity (proposed).",
    )
    MAX_COST_R: float = Field(
        default=0.25,
        description="Maximum allowable round-trip transaction cost as a fraction of initial risk 1R.",
    )

    # Cycle timings (in seconds unless named with _MIN suffix)
    CYCLE_SECONDS: int = Field(default=300, description="Main trading cycle interval (stated: 5 min).")
    MONITOR_SECONDS: int = Field(default=30, description="Position monitor interval (stated: 30 s).")
    QUOTE_MAX_AGE_SEC: int = Field(
        default=600,
        description="Maximum permissible age of price quote in seconds before treating as stale (stated: 600 s).",
    )
    SECTOR_REEVAL_MIN: int = Field(
        default=30, description="Sector re-evaluation interval in minutes (stated)."
    )

    # Entry/exit cutoffs (IST, 24 h strings)
    ENTRY_CUTOFF_IST: str = Field(
        default="15:00", description="No new entries after this time IST (stated)."
    )
    INTRADAY_SQUAREOFF_IST: str = Field(
        default="15:20", description="Intraday positions squared off at this time IST (stated)."
    )
    POSITION_IDLE_CUTOFF_IST: str = Field(
        default="15:00",
        description="IST time after which position manager idles when flat (replaces hardcoded 14:15).",
    )
    STALE_QUOTE_ACTION: str = Field(
        default="HOLD",
        description="Action when quote is stale and REST fallback fails: 'HOLD' or 'EXIT_MARKET'.",
    )
    KILLSWITCH_ACTION: str = Field(
        default="MONITOR",
        description="Position monitor action on kill-switch activation: 'MONITOR' (continue SL/TP) or 'FLATTEN' (force close).",
    )

    # Screener & Universe
    UNIVERSE_SOURCE: str = Field(
        default="default",
        description="Universe source: 'default' (curated) or 'dynamic' (filtered NSE universe).",
    )

    # Proposal / selection counts
    PROPOSALS_PER_CYCLE: int = Field(
        default=5, description="Strategy agents generate this many proposals per cycle (stated)."
    )
    SELECTED_PER_CYCLE: int = Field(
        default=2, description="Allocator selects this many proposals per cycle (stated)."
    )

    # Compliance / rate limits
    MAX_ORDERS_PER_SEC: int = Field(
        default=2,
        description="Max orders per second to stay within exchange thresholds (proposed).",
    )

    # Live trading safety controls
    LIVE_TRADING_ARMED: bool = Field(
        default=False,
        description="Explicit master arming switch required to execute real orders when MACROS_ENV=live.",
    )
    LIVE_PHASE_L_CONFIRMED: bool = Field(
        default=False,
        description="Phase L final confirmation switch required for real broker orders to execute.",
    )
    UPSTOX_ORDER_TYPE: str = Field(
        default="LIMIT",
        description="Default order type for live Upstox orders (LIMIT or MARKET).",
    )
    UPSTOX_POLL_TIMEOUT_SEC: float = Field(
        default=10.0,
        description="Timeout for order placement and fill polling at Upstox.",
    )
    UPSTOX_WS_FEED_ENABLED: bool = Field(
        default=False,
        description="Optional Upstox V3 WebSocket market data feed (default OFF; REST path remains primary).",
    )

    # LLM influence ceiling
    LLM_SCORE_INFLUENCE_CAP: float = Field(
        default=0.20,
        description="LLM score may move a signal at most this fraction (proposed).",
    )

    # Learner
    LEARN_MIN_TRADES: int = Field(
        default=30, description="Minimum trades before learner adjusts weights (proposed)."
    )
    ROLLBACK_TOLERANCE: float = Field(
        default=0.10,
        description="Rolling expectancy degradation fraction that triggers rollback (proposed).",
    )
    ROLLBACK_WINDOW_TRADES: int = Field(
        default=40,
        description="Rolling trade window used by dual-gate rollback evaluator.",
    )
    ROLLBACK_ABS_TOLERANCE_R: float = Field(
        default=0.35,
        description="Max acceptable mean-R drop vs baseline before Gate-1 fires (in R units).",
    )
    PARAM_DRIFT_CAP_PCT: float = Field(
        default=0.30,
        description="Max % any single parameter may drift from its initial seed value.",
    )
    LEARNER_COOLDOWN_DAYS: int = Field(
        default=5,
        description="Calendar days blocked between tuning runs after a rollback.",
    )
    MAX_TRADES_PER_DAY: int = Field(
        default=6,
        description="Hard daily trade count cap enforced at entry gate.",
    )
    SHADOW_WEIGHT: float = Field(
        default=0.5,
        description="Weight of shadow (non-executed) outcomes when updating the bandit (0–1).",
    )
    PARAM_CONSTRAINTS: dict[str, str] = Field(
        default_factory=lambda: {
            "sl_lt_tp": "sl_multiplier < tp_multiplier",
            "sizing_positive": "sizing_multiplier > 0",
            "confidence_range": "confidence_threshold > 0",
        },
        description="Named cross-param invariant expressions. Checked before every write.",
    )

    # ─────────────────────────────────────────────────────────────────────────
    # PARAM_BOUNDS — stub; Phase 8 fills in real ranges for every learnable param
    # ─────────────────────────────────────────────────────────────────────────
    # Format: {param_name: (min_value, max_value)}
    # The learner must clamp every output to these bounds before writing.

    PARAM_BOUNDS: dict[str, tuple[float, float]] = Field(
        default_factory=lambda: {
            "strategy_weight": (0.05, 0.80),
            "confidence_threshold": (0.45, 0.85),
            "sizing_multiplier": (0.5, 2.0),
            "tp_multiplier": (1.6, 5.0),
            "sl_multiplier": (0.8, 2.5),
            # Strategy parameter bounds
            "orb_range_bars": (1.0, 12.0),
            "orb_volume_mult": (1.0, 3.0),
            "vwap_pullback_atr_mult": (0.5, 3.0),
            "gap_min_pct": (0.5, 5.0),
            "sector_rs_zscore_thresh": (0.5, 3.0),
            "squeeze_keltner_mult": (1.0, 2.5),
            "mean_reversion_z_thresh": (1.5, 3.5),
            "mean_reversion_rsi_low": (5.0, 25.0),
            "mean_reversion_rsi_high": (75.0, 95.0),
            "donchian_period": (10.0, 50.0),
            "max_hold_days": (3.0, 30.0),
        },
        description="Min/max bounds for every learnable parameter. Learner must not exceed these.",
    )

    # ── Phase A/B/C Read-Only Configuration Constants ────────────────────────
    TIMEFRAME_MODE: str = Field(
        default="fixed",
        description="Timeframe selection mode ('fixed' | 'auto').",
    )
    TIMEFRAME_DEFAULT: str = Field(
        default="5m",
        description="Default trading timeframe ('5m' | '15m').",
    )
    ALLOWED_TIMEFRAMES: tuple[str, ...] = ("5m", "15m")
    SANITY_MAX_DEVIATION_PCT: float = Field(
        default=3.0,
        description="Max allowable price deviation percentage from last verified close before symbol halt.",
    )
    REACH_QUANTILE: float = Field(
        default=0.80,
        description="Quantile threshold of historical MFE required for target reachability gate.",
    )
    FEE_VIABILITY_K: float = Field(
        default=1.0,
        description="Maximum allowable ratio of required fee-covering SL% to ATR%.",
    )
    TF_MIN_DAYS: int = Field(
        default=15,
        description="Minimum trading days of history before timeframe switch.",
    )
    TF_MIN_TRADES: int = Field(
        default=30,
        description="Minimum trade sample size per timeframe before comparison.",
    )
    TF_SWITCH_MARGIN_R: float = Field(
        default=0.15,
        description="Minimum net R advantage required to justify timeframe switch.",
    )
    TF_COOLDOWN_DAYS: int = Field(
        default=5,
        description="Minimum days between timeframe adjustments.",
    )
    ACTIVE_QUOTE_MAX_AGE_SEC: int = Field(
        default=60,
        description="Active market quote age limit in seconds (replacing legacy 600s in active checks).",
    )
    DATA_FEED_FAIL_RATIO: float = Field(
        default=0.50,
        description="Fraction of symbols with fetch failures that triggers a data-feed freeze (0–1).",
    )
    DATA_FEED_HEALTHY_CYCLES_TO_CLEAR: int = Field(
        default=2,
        description="Consecutive healthy cycles required to clear a data-feed freeze.",
    )

    # ── Validators ────────────────────────────────────────────────────────────

    @field_validator("MACROS_ENV")
    @classmethod
    def validate_env(cls, v: str) -> str:
        allowed = {"dev", "paper", "live"}
        if v not in allowed:
            raise ValueError(f"MACROS_ENV must be one of {allowed}, got {v!r}")
        return v

    @field_validator("DAILY_LOSS_LIMIT_INR", "EQUITY_FLOOR_INR", "START_CAPITAL_INR")
    @classmethod
    def validate_positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError("Capital/loss limits must be positive.")
        return v

    @field_validator("SECTOR_REEVAL_MIN")
    @classmethod
    def validate_sector_reeval(cls, v: int) -> int:
        if v < 1 or v > 1440:
            raise ValueError(f"SECTOR_REEVAL_MIN must be between 1 and 1440 minutes, got {v}")
        return v

    @model_validator(mode="after")
    def validate_live_requires_armed(self) -> Settings:
        """Prevent live mode from being accidentally enabled without explicit arming."""
        if self.MACROS_ENV == "live":
            if not self.LIVE_TRADING_ARMED:
                raise ValueError(
                    "MACROS_ENV=live is configured but LIVE_TRADING_ARMED is false. "
                    "To execute real trades, set LIVE_TRADING_ARMED=true in .env. "
                    "Otherwise, set MACROS_ENV=paper for simulated execution."
                )
        return self

    @model_validator(mode="after")
    def validate_floor_below_capital(self) -> Settings:
        if self.EQUITY_FLOOR_INR >= self.START_CAPITAL_INR:
            raise ValueError(
                "EQUITY_FLOOR_INR must be less than START_CAPITAL_INR."
            )
        return self

    @model_validator(mode="after")
    def validate_at_least_one_mode_enabled(self) -> Settings:
        """Refuse to start if all trading modes are disabled."""
        if not (self.INTRADAY_ENABLED or self.MULTIDAY_ENABLED or self.CRYPTO_ENABLED):
            raise ValueError(
                "All trading modes are disabled. At least one of INTRADAY_ENABLED, "
                "MULTIDAY_ENABLED, or CRYPTO_ENABLED must be true."
            )
        return self

    def is_paper(self) -> bool:
        return self.MACROS_ENV == "paper"

    def is_dev(self) -> bool:
        return self.MACROS_ENV == "dev"

    def is_live(self) -> bool:
        return self.MACROS_ENV == "live"


# ── Module-level singleton ────────────────────────────────────────────────────
# Loaded once at import time; all modules import `settings` from here.
# The learner imports this but can never call settings.__setattr__; pydantic
# models are immutable after construction (model_config frozen would enforce
# this — set frozen=True in Phase 8 after confirming no mutation happens).

settings = Settings()  # type: ignore[call-arg]


# ── Redaction helper (used by logging filter) ─────────────────────────────────

_SECRET_FIELD_NAMES: frozenset[str] = frozenset(
    name
    for name, field_info in Settings.model_fields.items()
    if field_info.annotation is SecretStr
    or (
        hasattr(field_info, "metadata")
        and any(
            getattr(m, "__class__", None) is SecretStr for m in (field_info.metadata or [])
        )
    )
)


def is_secret_field(name: str) -> bool:
    """Return True if the settings field *name* holds a secret value."""
    return name in _SECRET_FIELD_NAMES


def redact_value(value: Any) -> str:
    """Return a safe placeholder string for a secret value."""
    return "***REDACTED***"


# ── Startup banner allow-list (strictly non-sensitive keys only) ──────────────

SAFE_STARTUP_CONFIG_ALLOWLIST: tuple[str, ...] = (
    "MACROS_ENV",
    "INTRADAY_ENABLED",
    "MULTIDAY_ENABLED",
    "CRYPTO_ENABLED",
    "CRYPTO_MAX_LEVERAGE",
    "STRATEGY_ORB_ENABLED",
    "STRATEGY_VWAP_PULLBACK_ENABLED",
    "STRATEGY_GAP_AND_GO_ENABLED",
    "STRATEGY_SECTOR_RS_ENABLED",
    "STRATEGY_SQUEEZE_BREAKOUT_ENABLED",
    "STRATEGY_MEAN_REVERSION_ENABLED",
    "STRATEGY_DONCHIAN_BREAKOUT_ENABLED",
    "START_CAPITAL_INR",
    "DAILY_LOSS_LIMIT_INR",
    "EQUITY_FLOOR_INR",
    "MAX_LEVERAGE",
    "MAX_RISK_PER_TRADE_PCT",
    "MAX_OPEN_POSITIONS",
    "SECTOR_RISK_BUDGET_PCT",
    "MAX_COST_R",
    "CYCLE_SECONDS",
    "MONITOR_SECONDS",
    "ACTIVE_QUOTE_MAX_AGE_SEC",
    "SECTOR_REEVAL_MIN",
    "ENTRY_CUTOFF_IST",
    "INTRADAY_SQUAREOFF_IST",
    "POSITION_IDLE_CUTOFF_IST",
    "UNIVERSE_SOURCE",
    "PROPOSALS_PER_CYCLE",
    "SELECTED_PER_CYCLE",
    "MAX_ORDERS_PER_SEC",
    "LIVE_TRADING_ARMED",
    "LIVE_PHASE_L_CONFIRMED",
    "UPSTOX_ORDER_TYPE",
    "UPSTOX_POLL_TIMEOUT_SEC",
    "LLM_SCORE_INFLUENCE_CAP",
    "KRONOS_SCORE_INFLUENCE_CAP",
    "LEARN_MIN_TRADES",
    "ROLLBACK_TOLERANCE",
    "ROLLBACK_WINDOW_TRADES",
    "ROLLBACK_ABS_TOLERANCE_R",
    "PARAM_DRIFT_CAP_PCT",
    "LEARNER_COOLDOWN_DAYS",
    "MAX_TRADES_PER_DAY",
    "SHADOW_WEIGHT",
    "PARAM_CONSTRAINTS",
    "PARAM_BOUNDS",
    "TIMEFRAME_MODE",
    "TIMEFRAME_DEFAULT",
    "ALLOWED_TIMEFRAMES",
    "SANITY_MAX_DEVIATION_PCT",
    "REACH_QUANTILE",
    # NOTE: FEE_VIABILITY_K is intentionally excluded from SAFE_STARTUP_CONFIG_ALLOWLIST.
    # The field is retained in Settings for config compatibility but is NOT used by
    # check_fee_viability() — the risk-capped fee_R model (Step 2) replaced the ATR-ratio
    # formula. It will appear in the sanity report with an UNUSED flag instead.
    "TF_MIN_DAYS",
    "TF_MIN_TRADES",
    "TF_SWITCH_MARGIN_R",
    "TF_COOLDOWN_DAYS",
)

FORBIDDEN_KEY_SUBSTRINGS: tuple[str, ...] = (
    "KEY", "SECRET", "TOKEN", "PIN", "PASSWORD", "TOTP", "URL"
)


def log_startup_config() -> dict[str, Any]:
    """Return a safe dict of non-secret config values suitable for INFO logging via strict allow-list."""
    safe: dict[str, Any] = {}
    for name in SAFE_STARTUP_CONFIG_ALLOWLIST:
        # Extra safety check: reject any key matching forbidden sensitive substrings
        if any(bad in name.upper() for bad in FORBIDDEN_KEY_SUBSTRINGS):
            continue
        if hasattr(settings, name):
            safe[name] = getattr(settings, name)
    safe["_loaded_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    safe["EFFECTIVE_TIMEFRAME"] = effective_timeframe()
    safe["WARMUP_SESSIONS"] = WARMUP_SESSIONS
    return safe


def effective_timeframe() -> str:
    """Resolve the bar timeframe. TIMEFRAME_MODE 'fixed' uses TIMEFRAME_DEFAULT."""
    default = str(getattr(settings, "TIMEFRAME_DEFAULT", "5m") or "5m")
    allowed = getattr(settings, "ALLOWED_TIMEFRAMES", ("5m", "15m"))
    if default not in allowed:
        default = "5m"
    return default


def get_startup_config_sanity_report() -> dict[str, Any]:
    """Inspects effective configuration against owner design targets and flags discrepancies."""
    flags: list[str] = []

    # 1. Capital and risk limit checks vs owner design targets (1000 / 100 / 800)
    if settings.START_CAPITAL_INR != 1000.0:
        flags.append(f"START_CAPITAL_INR={settings.START_CAPITAL_INR} (DIFFERS FROM DESIGN 1000.0 - owner to confirm)")
    if settings.DAILY_LOSS_LIMIT_INR != 100.0:
        flags.append(f"DAILY_LOSS_LIMIT_INR={settings.DAILY_LOSS_LIMIT_INR} (DIFFERS FROM DESIGN 100.0 - owner to confirm)")
    if settings.EQUITY_FLOOR_INR != 800.0:
        flags.append(f"EQUITY_FLOOR_INR={settings.EQUITY_FLOOR_INR} (DIFFERS FROM DESIGN 800.0 - owner to confirm)")

    # 2. IP Whitelist check
    ip = getattr(settings, "UPSTOX_WHITELISTED_IP", "")
    if ip in ("0.0.0.0", "127.0.0.1", ""):
        flags.append(f"UPSTOX_WHITELISTED_IP={ip} (PLACEHOLDER - live trading blocked)")

    # 3. Dual quote age keys notice
    flags.append(
        "QUOTE_MAX_AGE_SEC & ACTIVE_QUOTE_MAX_AGE_SEC: Sniper reads only ACTIVE_QUOTE_MAX_AGE_SEC (exec/position_manager.py:288,490)"
    )

    # 4. FEE_VIABILITY_K is loaded but NOT used in check_fee_viability() since the
    #    risk-capped fee_R model (Step 2) replaced the ATR-ratio formula.
    flags.append(
        "FEE_VIABILITY_K is loaded but NOT used in check_fee_viability() — "
        "the risk-capped fee_R model replaced the ATR-ratio formula. "
        "Safe to remove from PARAM_BOUNDS after owner confirmation. PARAM_BOUNDS entry retained."
    )

    # 5. USDINR_RATE / crypto guard
    if getattr(settings, "USDINR_RATE", None) is None and getattr(settings, "CRYPTO_ENABLED", False):
        flags.append(
            "CRYPTO_ENABLED=True but USDINR_RATE is None — "
            "crypto symbols will be refused by engine guard. "
            "Set CRYPTO_ENABLED=false (or provide USDINR_RATE) to suppress this warning."
        )

    # 6. Check active bounds vs proposed
    active_bounds = dict(settings.PARAM_BOUNDS)
    if active_bounds.get("strategy_weight", (0.0, 1.0))[0] <= 0.0:
        flags.append("PARAM_BOUNDS.strategy_weight allows 0.0 lower bound (looser than proposed 0.05)")

    active_constraints = dict(settings.PARAM_CONSTRAINTS)
    if "rr_ge_2" not in active_constraints and not any("2.0" in expr and "tp" in expr for expr in active_constraints.values()):
        flags.append("PARAM_CONSTRAINTS lacks explicit tp >= 2.0 * sl rule (proposed in PARAM_CONSTRAINTS_PROPOSED)")

    return {
        "flags": flags,
        "effective_safety_values": {
            "MACROS_ENV": settings.MACROS_ENV,
            "LIVE_TRADING_ARMED": settings.LIVE_TRADING_ARMED,
            "LIVE_PHASE_L_CONFIRMED": getattr(settings, "LIVE_PHASE_L_CONFIRMED", False),
            "START_CAPITAL_INR": settings.START_CAPITAL_INR,
            "DAILY_LOSS_LIMIT_INR": settings.DAILY_LOSS_LIMIT_INR,
            "EQUITY_FLOOR_INR": settings.EQUITY_FLOOR_INR,
            "UPSTOX_WHITELISTED_IP": settings.UPSTOX_WHITELISTED_IP,
            "ACTIVE_QUOTE_MAX_AGE_SEC": getattr(settings, "ACTIVE_QUOTE_MAX_AGE_SEC", 60),
        },
    }


# ── Proposed Bounds & Constraints (Read-Only Constants for Owner Review) ─────

PARAM_BOUNDS_PROPOSED: dict[str, tuple[float, float]] = {
    "strategy_weight": (0.05, 0.80),
    "confidence_threshold": (0.45, 0.85),
    "sl_multiplier": (0.8, 2.5),
    "tp_multiplier": (1.6, 5.0),
    "sizing_multiplier": (0.5, 2.0),
}

PARAM_CONSTRAINTS_PROPOSED: dict[str, str] = {
    "rr_ge_2": "tp_multiplier >= 2.0 * sl_multiplier",
}

# ── Scheduler & Learner Tunables (Read-Only Defaults) ─────────────────────────
LEARNER_RUN_TIME_IST: str = "15:35"
SESSION_FINALIZER_TIME_IST: str = "15:32"
MIN_SWEEP_BARS_PER_SYMBOL: int = 50
UPSTOX_HIST_MAX_DAYS_PER_REQ: int = 30
DEFAULT_HISTORICAL_BACKFILL_SESSIONS: int = 20
ROLLBACK_MIN_DAYS: int = 5
GRID_MIN_IMPROVEMENT_R: float = 0.15
GRID_MIN_DAYS: int = 10
GRID_MIN_TRADES: int = 30
BANDIT_MIN_WEIGHT: float = 0.05

# ── Warm-up / data-feed isolation (read-only; not env-overridable Settings) ──
# 15m: ceil(51 / 25) = 3 sessions; 5m: ceil(51 / 75) = 1, 3 covers both TFs.
WARMUP_SESSIONS: int = 3
SESSION_BARS_5M: int = 75
SESSION_BARS_15M: int = 25
BACKFILL_INTERVAL: str = "1m"
DATA_FEED_FAIL_RATIO: float = settings.DATA_FEED_FAIL_RATIO
DATA_FEED_HEALTHY_CYCLES_TO_CLEAR: int = settings.DATA_FEED_HEALTHY_CYCLES_TO_CLEAR
DATA_FEED_FREEZE_KEY: str = settings.DATA_FEED_FREEZE_KEY
DATA_FEED_HEALTHY_STREAK_KEY: str = "macros:data_feed:healthy_streak"
LOSS_LIMIT_FREEZE_KEY: str = settings.LOSS_LIMIT_FREEZE_KEY
GLOBAL_FREEZE_KEY: str = settings.GLOBAL_FREEZE_KEY


# Module-level read-only exports for convenience
TIMEFRAME_MODE = settings.TIMEFRAME_MODE
TIMEFRAME_DEFAULT = settings.TIMEFRAME_DEFAULT
ALLOWED_TIMEFRAMES = settings.ALLOWED_TIMEFRAMES
SANITY_MAX_DEVIATION_PCT = settings.SANITY_MAX_DEVIATION_PCT
REACH_QUANTILE = settings.REACH_QUANTILE
FEE_VIABILITY_K = settings.FEE_VIABILITY_K
TF_MIN_DAYS = settings.TF_MIN_DAYS
TF_MIN_TRADES = settings.TF_MIN_TRADES
TF_SWITCH_MARGIN_R = settings.TF_SWITCH_MARGIN_R
TF_COOLDOWN_DAYS = settings.TF_COOLDOWN_DAYS
ACTIVE_QUOTE_MAX_AGE_SEC = settings.ACTIVE_QUOTE_MAX_AGE_SEC
LIVE_PHASE_L_CONFIRMED = getattr(settings, "LIVE_PHASE_L_CONFIRMED", False)

REQUIRED_STARTUP_ENV_VARS: tuple[str, ...] = (
    "MACROS_ENV",
    "DATABASE_URL",
    "REDIS_URL",
    "REDIS_PASSWORD",
    "START_CAPITAL_INR",
    "DAILY_LOSS_LIMIT_INR",
    "EQUITY_FLOOR_INR",
)


def validate_required_startup_env(
    required_vars: tuple[str, ...] = REQUIRED_STARTUP_ENV_VARS,
    environ: dict[str, str] | None = None,
) -> None:
    """Fail fast at service startup if any required environment variable is missing or empty."""
    import os

    env_map = os.environ if environ is None else environ
    missing = [var for var in required_vars if not str(env_map.get(var, "")).strip()]
    if missing:
        raise RuntimeError(
            f"Startup aborted: missing required environment variable(s): {', '.join(missing)}"
        )
    logging.getLogger(__name__).info(
        "validate_required_startup_env OK (%d required vars present)", len(required_vars)
    )



