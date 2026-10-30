"""Self-tuning persistence: params_versions, learner_runs,
and new prediction columns (is_shadow, cost_r, breakeven_p,
params_version, is_fault).

Revision ID: 009_self_tuning_schema
Revises: 008_crypto_multiday
Create Date: 2026-10-29 20:30:00
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "009_self_tuning_schema"
down_revision: str | None = "008_crypto_multiday"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ── 1. params_versions table ───────────────────────────────────────────
    op.create_table(
        "params_versions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("baseline_mean_r", sa.Float(), server_default="0.0", nullable=False),
        sa.Column("baseline_win_rate", sa.Float(), server_default="0.5", nullable=False),
        sa.Column("baseline_sharpe", sa.Float(), server_default="1.0", nullable=False),
        sa.Column("is_rollback_pointer", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("rollback_from_version", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("version", name="uq_params_versions_version"),
    )
    op.create_index("ix_params_versions_version", "params_versions", ["version"])
    op.create_index("ix_params_versions_created_at", "params_versions", ["created_at"])

    # ── 2. learner_runs table ──────────────────────────────────────────────
    op.create_table(
        "learner_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column(
            "triggered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("trades_window", sa.Integer(), server_default="0", nullable=False),
        sa.Column("rolling_mean_r", sa.Float(), nullable=True),
        sa.Column("baseline_mean_r", sa.Float(), nullable=True),
        sa.Column("lcb_95", sa.Float(), nullable=True),
        sa.Column("rollback_triggered", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("params_version_before", sa.Integer(), nullable=True),
        sa.Column("params_version_after", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=32), server_default="PENDING", nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", name="uq_learner_runs_run_id"),
    )
    op.create_index("ix_learner_runs_triggered_at", "learner_runs", ["triggered_at"])
    op.create_index("ix_learner_runs_status", "learner_runs", ["status"])

    # ── 3. predictions table columns ───────────────────────────────────────
    op.add_column(
        "predictions",
        sa.Column("is_shadow", sa.Boolean(), server_default="false", nullable=False),
    )
    op.add_column("predictions", sa.Column("cost_r", sa.Float(), nullable=True))
    op.add_column("predictions", sa.Column("breakeven_p", sa.Float(), nullable=True))
    op.add_column("predictions", sa.Column("params_version", sa.Integer(), nullable=True))
    op.add_column(
        "predictions",
        sa.Column("is_fault", sa.Boolean(), server_default="false", nullable=False),
    )

    # ── 4. learner_parameters extra state column ───────────────────────────
    op.add_column("learner_parameters", sa.Column("extra_data", sa.Text(), nullable=True))

    # ── 5. Grants ─────────────────────────────────────────────────────────
    for table in ("params_versions", "learner_runs"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO core_rw")
        op.execute(f"GRANT SELECT ON {table} TO risk_rw")
        op.execute(f"GRANT SELECT ON {table} TO exec_rw")
        op.execute(f"GRANT SELECT ON {table} TO dash_ro")

    op.execute("GRANT USAGE, SELECT ON SEQUENCE params_versions_id_seq TO core_rw")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE learner_runs_id_seq TO core_rw")


def downgrade() -> None:
    op.drop_column("learner_parameters", "extra_data")
    op.drop_column("predictions", "is_fault")
    op.drop_column("predictions", "params_version")
    op.drop_column("predictions", "breakeven_p")
    op.drop_column("predictions", "cost_r")
    op.drop_column("predictions", "is_shadow")
    op.drop_table("learner_runs")
    op.drop_table("params_versions")
