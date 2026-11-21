"""
core/data/models.py — SQLAlchemy 2.0 Declarative Models for Macros.

Tables implemented for Phase 1:
- instruments
- candles
- audit_log
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
import uuid

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utc_now() -> datetime:
    """Return current UTC datetime."""
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy declarative models."""
    pass


class Instrument(Base):
    """
    Tradeable or tracked financial instrument.
    Covers NSE/BSE equities, indices, and crypto symbols (e.g. CoinDCX).
    """

    __tablename__ = "instruments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    exchange: Mapped[str] = mapped_column(String(16), nullable=False, index=True)  # NSE, BSE, COINDCX
    segment: Mapped[str] = mapped_column(String(16), nullable=False, default="EQUITY")  # EQUITY, CRYPTO, INDEX
    sector: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    lot_size: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tick_size: Mapped[float] = mapped_column(Float, nullable=False, default=0.05)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    candles: Mapped[list[Candle]] = relationship("Candle", back_populates="instrument", cascade="all, delete-orphan")

    def __repr__(self) -> str:
        return f"<Instrument symbol={self.symbol!r} exchange={self.exchange!r} active={self.is_active}>"


class Candle(Base):
    """
    OHLCV price candle.
    Supports intervals: 1m, 5m, 15m, 1h, 1d.
    Phase 1 primary interval is '5m'.
    """

    __tablename__ = "candles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    instrument_id: Mapped[int] = mapped_column(Integer, ForeignKey("instruments.id", ondelete="CASCADE"), nullable=False, index=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    open: Mapped[float] = mapped_column(Float, nullable=False)
    high: Mapped[float] = mapped_column(Float, nullable=False)
    low: Mapped[float] = mapped_column(Float, nullable=False)
    close: Mapped[float] = mapped_column(Float, nullable=False)
    volume: Mapped[float] = mapped_column(Float, nullable=False)
    interval: Mapped[str] = mapped_column(String(8), nullable=False, default="5m")  # e.g. '5m', '1m'
    source: Mapped[str] = mapped_column(String(32), nullable=False, default="upstox")  # upstox, coindcx
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    instrument: Mapped[Instrument] = relationship("Instrument", back_populates="candles")

    __table_args__ = (
        UniqueConstraint("instrument_id", "ts", "interval", name="uq_candle_instrument_ts_interval"),
        Index("ix_candles_instrument_interval_ts", "instrument_id", "interval", "ts"),
    )

    def __repr__(self) -> str:
        return (
            f"<Candle inst={self.instrument_id} ts={self.ts.isoformat()} "
            f"O={self.open} H={self.high} L={self.low} C={self.close} V={self.volume}>"
        )


class AuditLog(Base):
    """
    Append-only security and trading audit log.
    All app roles may INSERT, but UPDATE and DELETE are blocked by database rules/triggers.
    """

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, index=True)
    actor: Mapped[str] = mapped_column(String(64), nullable=False, index=True)  # core, risk_guard, exec, dashboard, login
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)  # token_created, freeze_activated, etc.
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="SUCCESS")  # SUCCESS, REJECTED, FAILED

    def __repr__(self) -> str:
        return f"<AuditLog id={self.id} ts={self.ts.isoformat()} actor={self.actor!r} action={self.action!r}>"


class Decision(Base):
    """
    Risk-guard decisions on proposals.
    Tracks approvals, rejections, and shrink modifications.
    """

    __tablename__ = "decisions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    proposal_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    verdict: Mapped[str] = mapped_column(String(32), nullable=False)  # APPROVED, SHRUNK, REJECTED
    requested_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    approved_qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    shrink_applied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, index=True)

    def __repr__(self) -> str:
        return f"<Decision prop={self.proposal_id} symbol={self.symbol} verdict={self.verdict} qty={self.approved_qty}>"


class Order(Base):
    """
    Executed or pending orders.
    Must carry HMAC signature from risk-guard.
    """

    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    side: Mapped[str] = mapped_column(String(16), nullable=False)  # BUY, SELL
    order_type: Mapped[str] = mapped_column(String(16), nullable=False, default="MARKET")
    product: Mapped[str] = mapped_column(String(16), nullable=False, default="MIS")  # MIS, CNC
    segment: Mapped[str] = mapped_column(String(16), nullable=False, default="EQUITY")  # EQUITY, CRYPTO
    leverage: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING")  # PENDING, FILLED, REJECTED, CANCELLED
    signature: Mapped[str] = mapped_column(String(128), nullable=False)
    reject_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class Fill(Base):
    """Order fills and transaction fees."""

    __tablename__ = "fills"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(String(64), ForeignKey("orders.order_id", ondelete="CASCADE"), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False)
    fill_price: Mapped[float] = mapped_column(Float, nullable=False)
    fill_qty: Mapped[int] = mapped_column(Integer, nullable=False)
    fee: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    slippage: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class Position(Base):
    """Active and closed positions."""

    __tablename__ = "positions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    product: Mapped[str] = mapped_column(String(16), nullable=False, default="MIS")  # MIS, CNC
    segment: Mapped[str] = mapped_column(String(16), nullable=False, default="EQUITY")  # EQUITY, CRYPTO
    qty: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    side: Mapped[str] = mapped_column(String(16), nullable=False, default="FLAT")  # LONG, SHORT, FLAT
    leverage: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    avg_entry_price: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    current_price: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    unrealized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    realized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    sl_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    tp_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    liquidation_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    margin_used: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    funding_fees: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    is_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, index=True)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class Trade(Base):
    """Completed round-trip trades with fee and PnL breakdown."""

    __tablename__ = "trades"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    trade_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    product: Mapped[str] = mapped_column(String(16), nullable=False, default="MIS")
    segment: Mapped[str] = mapped_column(String(16), nullable=False, default="EQUITY")
    side: Mapped[str] = mapped_column(String(16), nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    leverage: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    exit_price: Mapped[float] = mapped_column(Float, nullable=False)
    liquidation_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    gross_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    fees: Mapped[float] = mapped_column(Float, nullable=False)
    net_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    exit_reason: Mapped[str] = mapped_column(String(64), nullable=False)  # SL, TP, TRAIL, CUTOFF, SQUAREOFF, LIQUIDATION
    params_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    realized_r_gross: Mapped[float | None] = mapped_column(Float, nullable=True)
    realized_r_net: Mapped[float | None] = mapped_column(Float, nullable=True)
    entry_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    exit_ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class EquitySnapshot(Base):
    """Periodic equity balance, PnL, and kill switch freeze tracking."""

    __tablename__ = "equity_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, index=True)
    equity: Mapped[float] = mapped_column(Float, nullable=False)
    cash: Mapped[float] = mapped_column(Float, nullable=False)
    unrealized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    realized_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    daily_pnl: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    is_frozen: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    freeze_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)


class BacktestRun(Base):
    """Historical backtest execution summary, metrics, and walk-forward statistics."""

    __tablename__ = "backtest_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    strategy_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    strategy_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    timeframe: Mapped[str] = mapped_column(String(16), nullable=False, default="5m")
    start_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    initial_capital: Mapped[float] = mapped_column(Float, nullable=False, default=100000.0)
    final_equity: Mapped[float] = mapped_column(Float, nullable=False)
    net_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    total_trades: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    win_rate: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    profit_factor: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    max_drawdown_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    sharpe_ratio: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    walk_forward_metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    params: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="COMPLETED")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, index=True)


class BacktestTrade(Base):
    """Simulated trade executed during a backtest run."""

    __tablename__ = "backtest_trades"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    strategy_name: Mapped[str] = mapped_column(String(64), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    entry_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    exit_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    entry_price: Mapped[float] = mapped_column(Float, nullable=False)
    exit_price: Mapped[float] = mapped_column(Float, nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    gross_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    fees: Mapped[float] = mapped_column(Float, nullable=False)
    net_pnl: Mapped[float] = mapped_column(Float, nullable=False)
    exit_reason: Mapped[str] = mapped_column(String(32), nullable=False)


class Prediction(Base):
    """Strategy confidence and directional predictions paired with trade resolutions."""

    __tablename__ = "predictions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    cycle_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    strategy_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    predicted_confidence: Mapped[float] = mapped_column(Float, nullable=False)
    predicted_direction: Mapped[str] = mapped_column(String(16), nullable=False)
    actual_outcome: Mapped[str | None] = mapped_column(
        String(16), nullable=True
    )  # WIN, LOSS, BREAKEVEN
    realized_pnl: Mapped[float | None] = mapped_column(Float, nullable=True)
    brier_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_shadow: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    cost_r: Mapped[float | None] = mapped_column(Float, nullable=True)
    breakeven_p: Mapped[float | None] = mapped_column(Float, nullable=True)
    params_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    realized_r_gross: Mapped[float | None] = mapped_column(Float, nullable=True)
    realized_r_net: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_fault: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    system_fault: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class LearnerParameter(Base):
    """Current learned parameters, bounded intervals, and active versions."""

    __tablename__ = "learner_parameters"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    param_name: Mapped[str] = mapped_column(String(64), nullable=False)
    param_scope: Mapped[str] = mapped_column(String(64), nullable=False, default="global")
    current_value: Mapped[float] = mapped_column(Float, nullable=False)
    min_bound: Mapped[float] = mapped_column(Float, nullable=False)
    max_bound: Mapped[float] = mapped_column(Float, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    extra_data: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )


class LearnerHistory(Base):
    """Audit log of parameter tuning adaptations, bounding decisions, and rollbacks."""

    __tablename__ = "learner_history"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    param_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    param_scope: Mapped[str] = mapped_column(String(64), nullable=False, default="global")
    old_val: Mapped[float] = mapped_column(Float, nullable=False)
    new_val: Mapped[float] = mapped_column(Float, nullable=False)
    step_size: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(String(255), nullable=False)
    performance_delta: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="APPLIED", index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )


class ParamsVersion(Base):
    """Immutable versioned snapshot of all learner parameters."""

    __tablename__ = "params_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, unique=True, index=True)
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    baseline_mean_r: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    baseline_win_rate: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    baseline_sharpe: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    is_rollback_pointer: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rollback_from_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )

    def __repr__(self) -> str:
        return f"<ParamsVersion v={self.version} baseline_mean_r={self.baseline_mean_r}>"


class LearnerRun(Base):
    """Audit record for each post-market tuning run."""

    __tablename__ = "learner_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    run_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_superseded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    triggered_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    trades_window: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    rolling_mean_r: Mapped[float | None] = mapped_column(Float, nullable=True)
    baseline_mean_r: Mapped[float | None] = mapped_column(Float, nullable=True)
    lcb_95: Mapped[float | None] = mapped_column(Float, nullable=True)
    rollback_triggered: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    params_version_before: Mapped[int | None] = mapped_column(Integer, nullable=True)
    params_version_after: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING", index=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        UniqueConstraint("run_date", "attempt", name="uq_learner_runs_run_date_attempt"),
        Index("ix_learner_runs_run_date_attempt", "run_date", "attempt"),
    )

    def __repr__(self) -> str:
        return (
            f"<LearnerRun run_id={self.run_id!r} date={self.run_date} "
            f"att={self.attempt} status={self.status!r}>"
        )


class LearnerAdvisory(Base):
    """Advisory-only outcomes from off-market backtest sweeps."""

    __tablename__ = "learner_advisories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    candidate_params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    mean_r: Mapped[float] = mapped_column(Float, nullable=False)
    std_r: Mapped[float] = mapped_column(Float, nullable=False)
    p5_r: Mapped[float] = mapped_column(Float, nullable=False)
    p95_r: Mapped[float] = mapped_column(Float, nullable=False)
    n_candles: Mapped[int] = mapped_column(Integer, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )


class ParamChange(Base):
    """Immutable audit trail of parameter changes and rollback transitions."""

    __tablename__ = "param_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    param_name: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    before_version: Mapped[int] = mapped_column(Integer, nullable=False)
    after_version: Mapped[int] = mapped_column(Integer, nullable=False)
    before_value: Mapped[float] = mapped_column(Float, nullable=False)
    after_value: Mapped[float] = mapped_column(Float, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    n_trades: Mapped[int] = mapped_column(Integer, nullable=False)
    n_days: Mapped[int] = mapped_column(Integer, nullable=False)
    improvement_r: Mapped[float | None] = mapped_column(Float, nullable=True)
    ci_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    ci_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    bound_check_passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    rollback_pointer: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, index=True
    )


class ViabilityObservation(Base):
    """Diagnostic observations of symbols evaluated against the fee-viability pre-screen gate."""

    __tablename__ = "viability_observations"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    symbol: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    exchange: Mapped[str] = mapped_column(String(16), nullable=False)
    timeframe: Mapped[str] = mapped_column(String(8), nullable=False)
    atr_pct: Mapped[float] = mapped_column(Float, nullable=False)
    branch: Mapped[str] = mapped_column(String(16), nullable=False)
    stop_pct: Mapped[float] = mapped_column(Float, nullable=False)
    qty: Mapped[int] = mapped_column(Integer, nullable=False)
    notional: Mapped[float] = mapped_column(Float, nullable=False)
    fees: Mapped[float] = mapped_column(Float, nullable=False)
    fee_R: Mapped[float] = mapped_column(Float, nullable=False)
    reject_reason: Mapped[str] = mapped_column(String(64), nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    eval_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    __table_args__ = (
        UniqueConstraint("date", "symbol", "timeframe", name="uq_viability_obs_day_sym_tf"),
    )


class SessionFinalized(Base):
    """Marker indicating market session completed and raw 1m bars finalized."""

    __tablename__ = "session_finalized"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_date: Mapped[date] = mapped_column(Date, unique=True, nullable=False, index=True)
    finalized_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    symbols_ok: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    symbols_failed: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    total_bars_persisted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    def __repr__(self) -> str:
        return f"<SessionFinalized date={self.session_date} ok={len(self.symbols_ok)} failed={len(self.symbols_failed)}>"



