"""Add session_finalized table and learner_runs attempt/superseded semantics.

Revision ID: 012_session_finalized
Revises: 011_viability_observations
Create Date: 2026-11-05 16:30:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "012_session_finalized"
down_revision: str | None = "011_viability_observations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ── 1. session_finalized table ───────────────────────────────────────────
    op.create_table(
        "session_finalized",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("session_date", sa.Date(), nullable=False),
        sa.Column(
            "finalized_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "symbols_ok",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "symbols_failed",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("total_bars_persisted", sa.Integer(), server_default="0", nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_date", name="uq_session_finalized_date"),
    )
    op.create_index(
        "ix_session_finalized_session_date",
        "session_finalized",
        ["session_date"],
        unique=True,
    )

    # ── 2. learner_runs attempt and is_superseded columns ────────────────────
    op.add_column(
        "learner_runs",
        sa.Column("attempt", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "learner_runs",
        sa.Column("is_superseded", sa.Boolean(), server_default="false", nullable=False),
    )

    # Drop old unique index on run_date
    op.execute("DROP INDEX IF EXISTS uq_learner_runs_run_date")
    op.execute("DROP INDEX IF EXISTS ix_learner_runs_run_date")

    # Create composite unique constraint and index on (run_date, attempt)
    op.create_unique_constraint(
        "uq_learner_runs_run_date_attempt", "learner_runs", ["run_date", "attempt"]
    )
    op.create_index(
        "ix_learner_runs_run_date_attempt",
        "learner_runs",
        ["run_date", "attempt"],
    )

    # Permissions
    op.execute("GRANT ALL PRIVILEGES ON TABLE session_finalized TO core_rw")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE session_finalized_id_seq TO core_rw")


def downgrade() -> None:
    op.drop_constraint(
        "uq_learner_runs_run_date_attempt", "learner_runs", type_="unique"
    )
    op.drop_index("ix_learner_runs_run_date_attempt", table_name="learner_runs")
    op.drop_column("learner_runs", "is_superseded")
    op.drop_column("learner_runs", "attempt")
    op.create_unique_constraint("uq_learner_runs_run_date", "learner_runs", ["run_date"])
    op.create_index("ix_learner_runs_run_date", "learner_runs", ["run_date"])

    op.drop_index("ix_session_finalized_session_date", table_name="session_finalized")
    op.drop_table("session_finalized")
