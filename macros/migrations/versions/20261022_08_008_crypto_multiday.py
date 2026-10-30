"""crypto leverage, liquidation, and multiday CNC schema

Revision ID: 008_crypto_multiday
Revises: 007_learner_schema
Create Date: 2026-10-22 17:00:00

Adds:
  - positions: product (MIS/CNC), segment (EQUITY/CRYPTO), leverage, liquidation_price, margin_used, funding_fees
  - orders: segment, leverage
  - trades: product, segment, leverage, liquidation_price
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '008_crypto_multiday'
down_revision: Union[str, None] = '007_learner_schema'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── 1. positions table columns ─────────────────────────────────────────────
    op.add_column('positions', sa.Column('product', sa.String(length=16), server_default='MIS', nullable=False))
    op.add_column('positions', sa.Column('segment', sa.String(length=16), server_default='EQUITY', nullable=False))
    op.add_column('positions', sa.Column('leverage', sa.Float(), server_default='1.0', nullable=False))
    op.add_column('positions', sa.Column('liquidation_price', sa.Float(), nullable=True))
    op.add_column('positions', sa.Column('margin_used', sa.Float(), server_default='0.0', nullable=False))
    op.add_column('positions', sa.Column('funding_fees', sa.Float(), server_default='0.0', nullable=False))
    op.create_index('ix_positions_segment', 'positions', ['segment'])
    op.create_index('ix_positions_product', 'positions', ['product'])

    # ── 2. orders table columns ────────────────────────────────────────────────
    op.add_column('orders', sa.Column('segment', sa.String(length=16), server_default='EQUITY', nullable=False))
    op.add_column('orders', sa.Column('leverage', sa.Float(), server_default='1.0', nullable=False))

    # ── 3. trades table columns ────────────────────────────────────────────────
    op.add_column('trades', sa.Column('product', sa.String(length=16), server_default='MIS', nullable=False))
    op.add_column('trades', sa.Column('segment', sa.String(length=16), server_default='EQUITY', nullable=False))
    op.add_column('trades', sa.Column('leverage', sa.Float(), server_default='1.0', nullable=False))
    op.add_column('trades', sa.Column('liquidation_price', sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column('trades', 'liquidation_price')
    op.drop_column('trades', 'leverage')
    op.drop_column('trades', 'segment')
    op.drop_column('trades', 'product')

    op.drop_column('orders', 'leverage')
    op.drop_column('orders', 'segment')

    op.drop_index('ix_positions_product', table_name='positions')
    op.drop_index('ix_positions_segment', table_name='positions')
    op.drop_column('positions', 'funding_fees')
    op.drop_column('positions', 'margin_used')
    op.drop_column('positions', 'liquidation_price')
    op.drop_column('positions', 'leverage')
    op.drop_column('positions', 'segment')
    op.drop_column('positions', 'product')
