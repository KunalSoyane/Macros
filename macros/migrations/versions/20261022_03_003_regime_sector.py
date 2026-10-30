"""regime and sector analysis tables

Revision ID: 003_regime_sector
Revises: 002_risk_exec
Create Date: 2026-10-22 15:00:00

Adds:
  - regime_snapshots  (market volatility/trend regime classification)
  - sector_scores     (per-cycle sector ranking and bias)
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '003_regime_sector'
down_revision: Union[str, None] = '002_risk_exec'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── 1. regime_snapshots ─────────────────────────────────────────────────────
    op.create_table(
        'regime_snapshots',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('regime_label', sa.String(length=32), nullable=False),
        sa.Column('volatility_regime', sa.String(length=16), nullable=False),
        sa.Column('trend_regime', sa.String(length=16), nullable=False),
        sa.Column('metrics', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_regime_snapshots_ts', 'regime_snapshots', ['ts'])

    # ── 2. sector_scores ────────────────────────────────────────────────────────
    op.create_table(
        'sector_scores',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('sector', sa.String(length=64), nullable=False),
        sa.Column('score', sa.Float(), nullable=False),
        sa.Column('rank', sa.Integer(), nullable=False),
        sa.Column('bias', sa.String(length=8), nullable=False, server_default='NEUTRAL'),
        sa.Column('metrics', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_sector_scores_ts', 'sector_scores', ['ts'])
    op.create_index('ix_sector_scores_sector', 'sector_scores', ['sector'])

    # ── 3. Grants ────────────────────────────────────────────────────────────────
    for table in ('regime_snapshots', 'sector_scores'):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO core_rw")
        op.execute(f"GRANT SELECT ON {table} TO risk_rw")
        op.execute(f"GRANT SELECT ON {table} TO exec_rw")
        op.execute(f"GRANT SELECT ON {table} TO dash_ro")
        op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO core_rw")


def downgrade() -> None:
    op.drop_table('sector_scores')
    op.drop_table('regime_snapshots')
