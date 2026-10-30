"""research enrichment and macro events schema

Revision ID: 005_research_enrichment
Revises: 004_strategies_proposals
Create Date: 2026-10-22 15:30:00

Adds:
  - proposal_enrichments (sentiment score, sources, devil's advocate objections, provider used)
  - macro_events         (macro and earnings calendar for no-trade blackout windows)
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '005_research_enrichment'
down_revision: Union[str, None] = '004_strategies_proposals'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── 1. proposal_enrichments table ──────────────────────────────────────────
    op.create_table(
        'proposal_enrichments',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('proposal_id', sa.String(length=64), nullable=False),
        sa.Column('cycle_id', sa.String(length=64), nullable=False),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('sentiment_score', sa.Float(), nullable=False),
        sa.Column('base_confidence', sa.Float(), nullable=False),
        sa.Column('adjusted_confidence', sa.Float(), nullable=False),
        sa.Column('sources', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('objections', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('key_themes', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('source_conflict', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('in_no_trade_window', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('no_trade_reason', sa.Text(), nullable=True),
        sa.Column('llm_provider', sa.String(length=32), nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('proposal_id', name='uq_proposal_enrichment_id'),
    )
    op.create_index('ix_enrichments_proposal_id', 'proposal_enrichments', ['proposal_id'])
    op.create_index('ix_enrichments_cycle_id', 'proposal_enrichments', ['cycle_id'])
    op.create_index('ix_enrichments_symbol', 'proposal_enrichments', ['symbol'])
    op.create_index('ix_enrichments_ts', 'proposal_enrichments', ['ts'])

    # ── 2. macro_events table ──────────────────────────────────────────────────
    op.create_table(
        'macro_events',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('title', sa.String(length=128), nullable=False),
        sa.Column('event_time', sa.DateTime(timezone=True), nullable=False),
        sa.Column('impact', sa.String(length=16), nullable=False, server_default='HIGH'),
        sa.Column('symbol', sa.String(length=32), nullable=False, server_default='ALL'),
        sa.Column('blackout_before_min', sa.Integer(), nullable=False, server_default='30'),
        sa.Column('blackout_after_min', sa.Integer(), nullable=False, server_default='30'),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_macro_events_time', 'macro_events', ['event_time'])
    op.create_index('ix_macro_events_symbol', 'macro_events', ['symbol'])

    # ── 3. Grants ──────────────────────────────────────────────────────────────
    for table in ('proposal_enrichments', 'macro_events'):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO core_rw")
        op.execute(f"GRANT SELECT ON {table} TO risk_rw")
        op.execute(f"GRANT SELECT ON {table} TO exec_rw")
        op.execute(f"GRANT SELECT ON {table} TO dash_ro")

    op.execute("GRANT USAGE, SELECT ON SEQUENCE proposal_enrichments_id_seq TO core_rw")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE macro_events_id_seq TO core_rw")


def downgrade() -> None:
    op.drop_table('macro_events')
    op.drop_table('proposal_enrichments')
