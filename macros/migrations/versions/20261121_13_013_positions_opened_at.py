"""Add opened_at column to positions table idempotently.

Revision ID: 013_positions_opened_at
Revises: 012_session_finalized
Create Date: 2026-11-21 17:30:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


revision: str = "013_positions_opened_at"
down_revision: str | None = "012_session_finalized"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Idempotent column addition
    op.execute("""
        ALTER TABLE positions 
        ADD COLUMN IF NOT EXISTS opened_at TIMESTAMP WITH TIME ZONE DEFAULT now();
    """)
    op.execute("""
        UPDATE positions 
        SET opened_at = updated_at 
        WHERE opened_at IS NULL;
    """)


def downgrade() -> None:
    op.execute("ALTER TABLE positions DROP COLUMN IF EXISTS opened_at;")
