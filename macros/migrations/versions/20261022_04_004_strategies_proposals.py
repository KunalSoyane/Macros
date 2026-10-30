"""strategies and proposals schema

Revision ID: 004_strategies_proposals
Revises: 003_regime_sector
Create Date: 2026-10-22 15:16:00

Adds:
  - strategies   (plugin registry)
  - proposals    (one row per proposal per cycle)
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '004_strategies_proposals'
down_revision: Union[str, None] = '003_regime_sector'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── 1. strategies table ─────────────────────────────────────────────────────
    op.create_table(
        'strategies',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('name', sa.String(length=64), nullable=False),
        sa.Column('version', sa.String(length=16), nullable=False, server_default='1.0.0'),
        sa.Column('params', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default='true'),
        sa.Column('weight', sa.Float(), nullable=False, server_default='1.0'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('name', name='uq_strategy_name'),
    )
    op.create_index('ix_strategies_name', 'strategies', ['name'])
    op.create_index('ix_strategies_enabled', 'strategies', ['enabled'])

    # ── 2. proposals table ──────────────────────────────────────────────────────
    op.create_table(
        'proposals',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('proposal_id', sa.String(length=64), nullable=False),
        sa.Column('cycle_id', sa.String(length=64), nullable=False),
        sa.Column('strategy', sa.String(length=64), nullable=False),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('side', sa.String(length=8), nullable=False),
        sa.Column('entry_price', sa.Float(), nullable=False),
        sa.Column('sl', sa.Float(), nullable=False),
        sa.Column('tp', sa.Float(), nullable=False),
        sa.Column('requested_qty', sa.Integer(), nullable=False),
        sa.Column('risk_pct', sa.Float(), nullable=False),
        sa.Column('confidence', sa.Float(), nullable=False),
        sa.Column('reasoning', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('regime_label', sa.String(length=32), nullable=True),
        sa.Column('sector', sa.String(length=64), nullable=True),
        sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('proposal_id', name='uq_proposal_id'),
    )
    op.create_index('ix_proposals_cycle_id', 'proposals', ['cycle_id'])
    op.create_index('ix_proposals_symbol', 'proposals', ['symbol'])
    op.create_index('ix_proposals_strategy', 'proposals', ['strategy'])
    op.create_index('ix_proposals_ts', 'proposals', ['ts'])

    # ── 3. Grants ────────────────────────────────────────────────────────────────
    for table in ('strategies', 'proposals'):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO core_rw")
        op.execute(f"GRANT SELECT ON {table} TO risk_rw")
        op.execute(f"GRANT SELECT ON {table} TO exec_rw")
        op.execute(f"GRANT SELECT ON {table} TO dash_ro")

    op.execute("GRANT USAGE, SELECT ON SEQUENCE strategies_id_seq TO core_rw")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE proposals_id_seq TO core_rw")

    # ── 4. Seed built-in strategies ─────────────────────────────────────────────
    op.execute("""
        INSERT INTO strategies (name, version, params, enabled, weight) VALUES
        ('momentum',       '1.0.0', '{"rsi_min": 55, "atr_sl_mult": 1.5, "atr_tp_mult": 3.0}', true, 1.0),
        ('mean_reversion', '1.0.0', '{"rsi_max": 35, "atr_sl_mult": 1.5, "atr_tp_mult": 2.5}', true, 1.0),
        ('breakout',       '1.0.0', '{"volume_ratio_min": 1.5, "atr_sl_mult": 1.5, "atr_tp_mult": 3.0}', true, 1.0)
        ON CONFLICT (name) DO NOTHING
    """)


def downgrade() -> None:
    op.drop_table('proposals')
    op.drop_table('strategies')
