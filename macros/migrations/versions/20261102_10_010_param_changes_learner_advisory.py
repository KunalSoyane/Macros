"""Add param_changes and learner_advisory tables, run_date to learner_runs, and realized R columns.

Revision ID: 010_param_changes_learner_advisory
Revises: 009_self_tuning_schema
Create Date: 2026-11-02 17:25:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "010_param_changes_learner_advisory"
down_revision: str | None = "009_self_tuning_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ── 1. learner_advisories table ─────────────────────────────────────────
    op.create_table(
        "learner_advisories",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("run_date", sa.Date(), nullable=False),
        sa.Column("candidate_params", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("mean_r", sa.Float(), nullable=False),
        sa.Column("std_r", sa.Float(), nullable=False),
        sa.Column("p5_r", sa.Float(), nullable=False),
        sa.Column("p95_r", sa.Float(), nullable=False),
        sa.Column("n_candles", sa.Integer(), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_learner_advisories_run_date", "learner_advisories", ["run_date"])
    op.create_index("ix_learner_advisories_created_at", "learner_advisories", ["created_at"])

    # ── 2. param_changes table ──────────────────────────────────────────────
    op.create_table(
        "param_changes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("param_name", sa.String(length=64), nullable=False),
        sa.Column("before_version", sa.Integer(), nullable=False),
        sa.Column("after_version", sa.Integer(), nullable=False),
        sa.Column("before_value", sa.Float(), nullable=False),
        sa.Column("after_value", sa.Float(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("n_trades", sa.Integer(), nullable=False),
        sa.Column("n_days", sa.Integer(), nullable=False),
        sa.Column("improvement_r", sa.Float(), nullable=True),
        sa.Column("ci_low", sa.Float(), nullable=True),
        sa.Column("ci_high", sa.Float(), nullable=True),
        sa.Column("bound_check_passed", sa.Boolean(), server_default="true", nullable=False),
        sa.Column("rollback_pointer", sa.Boolean(), server_default="false", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_param_changes_run_id", "param_changes", ["run_id"])
    op.create_index("ix_param_changes_param_name", "param_changes", ["param_name"])
    op.create_index("ix_param_changes_created_at", "param_changes", ["created_at"])

    # ── 3. learner_runs run_date column ─────────────────────────────────────
    op.add_column("learner_runs", sa.Column("run_date", sa.Date(), nullable=True))
    op.create_unique_constraint("uq_learner_runs_run_date", "learner_runs", ["run_date"])
    op.create_index("ix_learner_runs_run_date", "learner_runs", ["run_date"])

    # ── 4. trades table columns ─────────────────────────────────────────────
    op.add_column("trades", sa.Column("params_version", sa.Integer(), nullable=True))
    op.add_column("trades", sa.Column("realized_r_gross", sa.Float(), nullable=True))
    op.add_column("trades", sa.Column("realized_r_net", sa.Float(), nullable=True))

    # ── 5. predictions table columns ────────────────────────────────────────
    op.add_column("predictions", sa.Column("realized_r_gross", sa.Float(), nullable=True))
    op.add_column("predictions", sa.Column("realized_r_net", sa.Float(), nullable=True))
    op.add_column(
        "predictions",
        sa.Column("system_fault", sa.Boolean(), server_default="false", nullable=False),
    )

    # ── 6. Role grants for least privilege ──────────────────────────────────
    for table in ("learner_advisories", "param_changes"):
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO core_rw")
        op.execute(f"GRANT SELECT ON {table} TO risk_rw")
        op.execute(f"GRANT SELECT ON {table} TO exec_rw")
        op.execute(f"GRANT SELECT ON {table} TO dash_ro")

    op.execute("GRANT USAGE, SELECT ON SEQUENCE learner_advisories_id_seq TO core_rw")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE param_changes_id_seq TO core_rw")


def downgrade() -> None:
    op.drop_column("predictions", "system_fault")
    op.drop_column("predictions", "realized_r_net")
    op.drop_column("predictions", "realized_r_gross")

    op.drop_column("trades", "realized_r_net")
    op.drop_column("trades", "realized_r_gross")
    op.drop_column("trades", "params_version")

    op.drop_constraint("uq_learner_runs_run_date", "learner_runs", type_="unique")
    op.drop_index("ix_learner_runs_run_date", table_name="learner_runs")
    op.drop_column("learner_runs", "run_date")

    op.drop_table("param_changes")
    op.drop_table("learner_advisories")
