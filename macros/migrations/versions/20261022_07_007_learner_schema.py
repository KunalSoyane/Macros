"""learner schema for predictions, parameters, and adaptation history

Revision ID: 007_learner_schema
Revises: 006_backtest_schema
Create Date: 2026-10-22 16:30:00

Adds:
  - predictions        (model & strategy confidence, outcomes, Brier scores)
  - learner_parameters (current tuned parameters and bounded intervals)
  - learner_history    (audit trail of parameter adaptations and rollbacks)
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '007_learner_schema'
down_revision: Union[str, None] = '006_backtest_schema'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── 1. predictions table ───────────────────────────────────────────────────
    op.create_table(
        'predictions',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('cycle_id', sa.String(length=64), nullable=False),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('strategy_name', sa.String(length=64), nullable=False),
        sa.Column('predicted_confidence', sa.Float(), nullable=False),
        sa.Column('predicted_direction', sa.String(length=16), nullable=False),
        sa.Column('actual_outcome', sa.String(length=16), nullable=True),  # WIN, LOSS, BREAKEVEN
        sa.Column('realized_pnl', sa.Float(), nullable=True),
        sa.Column('brier_score', sa.Float(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('resolved_at', sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_predictions_cycle_id', 'predictions', ['cycle_id'])
    op.create_index('ix_predictions_symbol', 'predictions', ['symbol'])
    op.create_index('ix_predictions_strategy_name', 'predictions', ['strategy_name'])
    op.create_index('ix_predictions_created_at', 'predictions', ['created_at'])

    # ── 2. learner_parameters table ────────────────────────────────────────────
    op.create_table(
        'learner_parameters',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('param_name', sa.String(length=64), nullable=False),
        sa.Column('param_scope', sa.String(length=64), nullable=False, server_default='global'),
        sa.Column('current_value', sa.Float(), nullable=False),
        sa.Column('min_bound', sa.Float(), nullable=False),
        sa.Column('max_bound', sa.Float(), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('param_name', 'param_scope', name='uq_learner_param_name_scope'),
    )

    # ── 3. learner_history table ───────────────────────────────────────────────
    op.create_table(
        'learner_history',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('param_name', sa.String(length=64), nullable=False),
        sa.Column('param_scope', sa.String(length=64), nullable=False, server_default='global'),
        sa.Column('old_val', sa.Float(), nullable=False),
        sa.Column('new_val', sa.Float(), nullable=False),
        sa.Column('step_size', sa.Float(), nullable=False),
        sa.Column('reason', sa.String(length=255), nullable=False),
        sa.Column('performance_delta', sa.Float(), nullable=True),
        sa.Column('status', sa.String(length=32), nullable=False, server_default='APPLIED'),  # APPLIED, ROLLED_BACK, REJECTED_BOUNDS
        sa.Column('version', sa.Integer(), nullable=False, server_default='1'),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('ix_learner_history_param_name', 'learner_history', ['param_name'])
    op.create_index('ix_learner_history_status', 'learner_history', ['status'])
    op.create_index('ix_learner_history_created_at', 'learner_history', ['created_at'])

    # ── 4. Grants ──────────────────────────────────────────────────────────────
    for table in ('predictions', 'learner_parameters', 'learner_history'):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO core_rw")
        op.execute(f"GRANT SELECT ON {table} TO risk_rw")
        op.execute(f"GRANT SELECT ON {table} TO exec_rw")
        op.execute(f"GRANT SELECT ON {table} TO dash_ro")

    op.execute("GRANT USAGE, SELECT ON SEQUENCE predictions_id_seq TO core_rw")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE learner_parameters_id_seq TO core_rw")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE learner_history_id_seq TO core_rw")


def downgrade() -> None:
    op.drop_table('learner_history')
    op.drop_table('learner_parameters')
    op.drop_table('predictions')
