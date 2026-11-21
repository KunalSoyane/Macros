"""
macros/scripts/migrate_positions_opened_at.py — Idempotent migration script for positions.opened_at.

Can be run standalone against PostgreSQL:
  python macros/scripts/migrate_positions_opened_at.py
"""

from __future__ import annotations

import os
import sys
from sqlalchemy import text, create_engine

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.data.db import get_database_url


def run_migration(db_url: str | None = None) -> None:
    target_url = db_url or get_database_url()
    # Handle host docker mapping if executing from host (not inside container)
    if not os.path.exists("/.dockerenv") and "postgres:5432" in target_url:
        target_url = target_url.replace("postgres:5432", "localhost:5432")

    engine = create_engine(target_url)
    with engine.begin() as conn:
        print("Checking positions table schema before migration...")
        cols_before = [
            r[0] for r in conn.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'positions';"
            )).fetchall()
        ]
        print(f"Columns before: {cols_before}")

        print("Executing idempotent migration statement...")
        conn.execute(text("""
            ALTER TABLE positions 
            ADD COLUMN IF NOT EXISTS opened_at TIMESTAMP WITH TIME ZONE DEFAULT now();
        """))
        conn.execute(text("""
            UPDATE positions 
            SET opened_at = updated_at 
            WHERE opened_at IS NULL;
        """))

        cols_after = [
            r[0] for r in conn.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'positions';"
            )).fetchall()
        ]
        print(f"Columns after:  {cols_after}")
        added = set(cols_after) - set(cols_before)
        print(f"Schema diff: {added if added else 'No schema changes needed (column already exists - idempotent)'}")


if __name__ == "__main__":
    url_arg = sys.argv[1] if len(sys.argv) > 1 else None
    run_migration(url_arg)
