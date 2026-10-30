"""risk and execution schema and role grants

Revision ID: 002_risk_exec
Revises: 001_initial
Create Date: 2026-10-22 14:40:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '002_risk_exec'
down_revision: Union[str, None] = '001_initial'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── 1. Create decisions table ───────────────────────────────────────────────
    op.create_table(
        'decisions',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('proposal_id', sa.String(length=64), nullable=False),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('strategy', sa.String(length=64), nullable=False),
        sa.Column('verdict', sa.String(length=32), nullable=False),
        sa.Column('requested_qty', sa.Integer(), nullable=False),
        sa.Column('approved_qty', sa.Integer(), server_default='0', nullable=False),
        sa.Column('shrink_applied', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('reason', sa.String(length=255), nullable=True),
        sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_decisions_proposal_id', 'decisions', ['proposal_id'])
    op.create_index('ix_decisions_symbol', 'decisions', ['symbol'])
    op.create_index('ix_decisions_ts', 'decisions', ['ts'])

    # ── 2. Create orders table ─────────────────────────────────────────────────
    op.create_table(
        'orders',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('order_id', sa.String(length=64), nullable=False),
        sa.Column('idempotency_key', sa.String(length=128), nullable=False),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('side', sa.String(length=16), nullable=False),
        sa.Column('order_type', sa.String(length=16), server_default='MARKET', nullable=False),
        sa.Column('product', sa.String(length=16), server_default='MIS', nullable=False),
        sa.Column('qty', sa.Integer(), nullable=False),
        sa.Column('price', sa.Float(), nullable=False),
        sa.Column('status', sa.String(length=32), server_default='PENDING', nullable=False),
        sa.Column('signature', sa.String(length=128), nullable=False),
        sa.Column('reject_reason', sa.String(length=255), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('order_id', name='uq_order_order_id'),
        sa.UniqueConstraint('idempotency_key', name='uq_order_idempotency_key')
    )
    op.create_index('ix_orders_order_id', 'orders', ['order_id'], unique=True)
    op.create_index('ix_orders_symbol', 'orders', ['symbol'])

    # ── 3. Create fills table ──────────────────────────────────────────────────
    op.create_table(
        'fills',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('order_id', sa.String(length=64), nullable=False),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('fill_price', sa.Float(), nullable=False),
        sa.Column('fill_qty', sa.Integer(), nullable=False),
        sa.Column('fee', sa.Float(), server_default='0', nullable=False),
        sa.Column('slippage', sa.Float(), server_default='0', nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['order_id'], ['orders.order_id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_fills_order_id', 'fills', ['order_id'])

    # ── 4. Create positions table ──────────────────────────────────────────────
    op.create_table(
        'positions',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('qty', sa.Integer(), server_default='0', nullable=False),
        sa.Column('side', sa.String(length=16), server_default='FLAT', nullable=False),
        sa.Column('avg_entry_price', sa.Float(), server_default='0', nullable=False),
        sa.Column('current_price', sa.Float(), server_default='0', nullable=False),
        sa.Column('unrealized_pnl', sa.Float(), server_default='0', nullable=False),
        sa.Column('realized_pnl', sa.Float(), server_default='0', nullable=False),
        sa.Column('sl_price', sa.Float(), nullable=True),
        sa.Column('tp_price', sa.Float(), nullable=True),
        sa.Column('is_open', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('symbol', name='uq_position_symbol')
    )
    op.create_index('ix_positions_symbol', 'positions', ['symbol'], unique=True)
    op.create_index('ix_positions_is_open', 'positions', ['is_open'])

    # ── 5. Create trades table ─────────────────────────────────────────────────
    op.create_table(
        'trades',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('trade_id', sa.String(length=64), nullable=False),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('side', sa.String(length=16), nullable=False),
        sa.Column('qty', sa.Integer(), nullable=False),
        sa.Column('entry_price', sa.Float(), nullable=False),
        sa.Column('exit_price', sa.Float(), nullable=False),
        sa.Column('gross_pnl', sa.Float(), nullable=False),
        sa.Column('fees', sa.Float(), nullable=False),
        sa.Column('net_pnl', sa.Float(), nullable=False),
        sa.Column('exit_reason', sa.String(length=64), nullable=False),
        sa.Column('entry_ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('exit_ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('trade_id', name='uq_trade_trade_id')
    )
    op.create_index('ix_trades_trade_id', 'trades', ['trade_id'], unique=True)
    op.create_index('ix_trades_symbol', 'trades', ['symbol'])

    # ── 6. Create equity_snapshots table ───────────────────────────────────────
    op.create_table(
        'equity_snapshots',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('equity', sa.Float(), nullable=False),
        sa.Column('cash', sa.Float(), nullable=False),
        sa.Column('unrealized_pnl', sa.Float(), server_default='0', nullable=False),
        sa.Column('realized_pnl', sa.Float(), server_default='0', nullable=False),
        sa.Column('daily_pnl', sa.Float(), server_default='0', nullable=False),
        sa.Column('is_frozen', sa.Boolean(), server_default='false', nullable=False),
        sa.Column('freeze_reason', sa.String(length=64), nullable=True),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_equity_snapshots_ts', 'equity_snapshots', ['ts'])

    # ── 7. Grants for Phase 2 tables ───────────────────────────────────────────
    # dash_ro: SELECT only on all new tables
    op.execute("""
    GRANT SELECT ON decisions, orders, fills, positions, trades, equity_snapshots TO dash_ro;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO dash_ro;
    """)

    # risk_rw: owns decisions and equity_snapshots
    op.execute("""
    GRANT SELECT, INSERT, UPDATE, DELETE ON decisions, equity_snapshots TO risk_rw;
    GRANT SELECT ON orders, fills, positions, trades TO risk_rw;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO risk_rw;
    """)

    # exec_rw: owns orders, fills, positions, trades
    op.execute("""
    GRANT SELECT, INSERT, UPDATE, DELETE ON orders, fills, positions, trades TO exec_rw;
    GRANT SELECT ON decisions, equity_snapshots TO exec_rw;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO exec_rw;
    """)

    # core_rw: views decisions, positions, equity_snapshots
    op.execute("""
    GRANT SELECT ON decisions, orders, fills, positions, trades, equity_snapshots TO core_rw;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO core_rw;
    """)


def downgrade() -> None:
    op.drop_table('equity_snapshots')
    op.drop_table('trades')
    op.drop_table('positions')
    op.drop_table('fills')
    op.drop_table('orders')
    op.drop_table('decisions')
