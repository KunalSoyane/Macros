"""backtest runs and trades schema

Revision ID: 006_backtest_schema
Revises: 005_research_enrichment
Create Date: 2026-10-22 16:15:00

Adds:
  - backtest_runs   (historical performance, metrics, walk-forward splits)
  - backtest_trades (simulated trades with exact fee breakdown and slippage)
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '006_backtest_schema'
down_revision: Union[str, None] = '005_research_enrichment'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── 1. backtest_runs table ────────────────────────────────────────────────
    op.create_table(
        'backtest_runs',
        sa.Column('id', sa.String(length=36), nullable=False),
        sa.Column('strategy_name', sa.String(length=64), nullable=False),
        sa.Column('strategy_version', sa.String(length=32), nullable=False, server_default='1.0.0'),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('timeframe', sa.String(length=16), nullable=False, server_default='5m'),
        sa.Column('start_date', sa.DateTime(timezone=True), nullable=False),
        sa.Column('end_date', sa.DateTime(timezone=True), nullable=False),
        sa.Column('initial_capital', sa.Float(), nullable=False, server_default='100000.0'),
        sa.Column('final_equity', sa.Float(), nullable=False),
        sa.Column('net_pnl', sa.Float(), nullable=False),
        sa.Column('total_trades', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('win_rate', sa.Float(), nullable=False, server_default='0.0'),
        sa.Column('profit_factor', sa.Float(), nullable=False, server_default='0.0'),
        sa.Column('max_drawdown_pct', sa.Float(), nullable=False, server_default='0.0'),
        sa.Column('sharpe_ratio', sa.Float(), nullable=False, server_default='0.0'),
        sa.Column('metrics', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('walk_forward_metrics', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('params', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('status', sa.String(length=16), nullable=False, server_default='COMPLETED'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_backtest_runs_strategy_name', 'backtest_runs', ['strategy_name'])
    op.create_index('ix_backtest_runs_symbol', 'backtest_runs', ['symbol'])
    op.create_index('ix_backtest_runs_created_at', 'backtest_runs', ['created_at'])

    # ── 2. backtest_trades table ──────────────────────────────────────────────
    op.create_table(
        'backtest_trades',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('run_id', sa.String(length=36), nullable=False),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('strategy_name', sa.String(length=64), nullable=False),
        sa.Column('side', sa.String(length=8), nullable=False),
        sa.Column('entry_time', sa.DateTime(timezone=True), nullable=False),
        sa.Column('exit_time', sa.DateTime(timezone=True), nullable=False),
        sa.Column('entry_price', sa.Float(), nullable=False),
        sa.Column('exit_price', sa.Float(), nullable=False),
        sa.Column('qty', sa.Integer(), nullable=False),
        sa.Column('gross_pnl', sa.Float(), nullable=False),
        sa.Column('fees', sa.Float(), nullable=False),
        sa.Column('net_pnl', sa.Float(), nullable=False),
        sa.Column('exit_reason', sa.String(length=32), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_backtest_trades_run_id', 'backtest_trades', ['run_id'])
    op.create_index('ix_backtest_trades_symbol', 'backtest_trades', ['symbol'])

    # ── 3. Grants ─────────────────────────────────────────────────────────────
    for table in ('backtest_runs', 'backtest_trades'):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO core_rw")
        op.execute(f"GRANT SELECT ON {table} TO risk_rw")
        op.execute(f"GRANT SELECT ON {table} TO exec_rw")
        op.execute(f"GRANT SELECT ON {table} TO dash_ro")

    op.execute("GRANT USAGE, SELECT ON SEQUENCE backtest_trades_id_seq TO core_rw")


def downgrade() -> None:
    op.drop_table('backtest_trades')
    op.drop_table('backtest_runs')
