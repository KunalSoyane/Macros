"""Add viability_observations table for fee viability gate tracking.

Revision ID: 011_viability_observations
Revises: 010_param_changes_advisory
Create Date: 2026-11-05 15:53:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "011_viability_observations"
down_revision: str | None = "010_param_changes_advisory"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "viability_observations",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("date", sa.Date(), nullable=False),
        sa.Column("symbol", sa.String(length=32), nullable=False),
        sa.Column("exchange", sa.String(length=16), nullable=False),
        sa.Column("timeframe", sa.String(length=8), nullable=False),
        sa.Column("atr_pct", sa.Float(), nullable=False),
        sa.Column("branch", sa.String(length=16), nullable=False),
        sa.Column("stop_pct", sa.Float(), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("notional", sa.Float(), nullable=False),
        sa.Column("fees", sa.Float(), nullable=False),
        sa.Column("fee_R", sa.Float(), nullable=False),
        sa.Column("reject_reason", sa.String(length=64), nullable=False),
        sa.Column("last_seen", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("eval_count", sa.Integer(), server_default="1", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("date", "symbol", "timeframe", name="uq_viability_obs_day_sym_tf"),
    )
    op.create_index(op.f("ix_viability_observations_date"), "viability_observations", ["date"], unique=False)
    op.create_index(op.f("ix_viability_observations_symbol"), "viability_observations", ["symbol"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_viability_observations_symbol"), table_name="viability_observations")
    op.drop_index(op.f("ix_viability_observations_date"), table_name="viability_observations")
    op.drop_table("viability_observations")

