"""initial schema and roles

Revision ID: 001_initial
Revises: 
Create Date: 2026-10-22 14:00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = '001_initial'
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ── 1. Create tables ──────────────────────────────────────────────────────────
    op.create_table(
        'instruments',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('symbol', sa.String(length=32), nullable=False),
        sa.Column('exchange', sa.String(length=16), nullable=False),
        sa.Column('segment', sa.String(length=16), server_default='EQUITY', nullable=False),
        sa.Column('sector', sa.String(length=64), nullable=True),
        sa.Column('lot_size', sa.Integer(), server_default='1', nullable=False),
        sa.Column('tick_size', sa.Float(), server_default='0.05', nullable=False),
        sa.Column('is_active', sa.Boolean(), server_default='true', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('symbol', name='uq_instrument_symbol')
    )
    op.create_index('ix_instruments_symbol', 'instruments', ['symbol'], unique=True)
    op.create_index('ix_instruments_exchange', 'instruments', ['exchange'])
    op.create_index('ix_instruments_sector', 'instruments', ['sector'])
    op.create_index('ix_instruments_is_active', 'instruments', ['is_active'])

    op.create_table(
        'candles',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('instrument_id', sa.Integer(), nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), nullable=False),
        sa.Column('open', sa.Float(), nullable=False),
        sa.Column('high', sa.Float(), nullable=False),
        sa.Column('low', sa.Float(), nullable=False),
        sa.Column('close', sa.Float(), nullable=False),
        sa.Column('volume', sa.Float(), nullable=False),
        sa.Column('interval', sa.String(length=8), server_default='5m', nullable=False),
        sa.Column('source', sa.String(length=32), server_default='upstox', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['instrument_id'], ['instruments.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('instrument_id', 'ts', 'interval', name='uq_candle_instrument_ts_interval')
    )
    op.create_index('ix_candles_ts', 'candles', ['ts'])
    op.create_index('ix_candles_instrument_interval_ts', 'candles', ['instrument_id', 'interval', 'ts'])

    op.create_table(
        'audit_log',
        sa.Column('id', sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column('ts', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('actor', sa.String(length=64), nullable=False),
        sa.Column('action', sa.String(length=64), nullable=False),
        sa.Column('payload', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('ip_address', sa.String(length=45), nullable=True),
        sa.Column('status', sa.String(length=32), server_default='SUCCESS', nullable=False),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_audit_log_ts', 'audit_log', ['ts'])
    op.create_index('ix_audit_log_actor', 'audit_log', ['actor'])
    op.create_index('ix_audit_log_action', 'audit_log', ['action'])

    # ── 2. Enforce Append-Only on audit_log via trigger ─────────────────────────
    op.execute("""
    CREATE OR REPLACE FUNCTION prevent_audit_log_modifications()
    RETURNS TRIGGER AS $$
    BEGIN
        RAISE EXCEPTION 'audit_log is append-only: UPDATE and DELETE operations are forbidden.';
    END;
    $$ LANGUAGE plpgsql;
    """)

    op.execute("""
    CREATE TRIGGER trg_audit_log_immutable
    BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION prevent_audit_log_modifications();
    """)

    # ── 3. Roles creation and grants ─────────────────────────────────────────────
    # Create roles if they don't already exist
    op.execute("""
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'core_rw') THEN
            CREATE ROLE core_rw WITH LOGIN PASSWORD 'core_rw_pw_2026';
        END IF;
        IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'risk_rw') THEN
            CREATE ROLE risk_rw WITH LOGIN PASSWORD 'risk_rw_pw_2026';
        END IF;
        IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'exec_rw') THEN
            CREATE ROLE exec_rw WITH LOGIN PASSWORD 'exec_rw_pw_2026';
        END IF;
        IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'dash_ro') THEN
            CREATE ROLE dash_ro WITH LOGIN PASSWORD 'dash_ro_pw_2026';
        END IF;
    END
    $$;
    """)

    # Grants:
    # dash_ro: strictly SELECT only
    op.execute("""
    GRANT USAGE ON SCHEMA public TO dash_ro, core_rw, risk_rw, exec_rw;
    GRANT SELECT ON ALL TABLES IN SCHEMA public TO dash_ro;
    GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO dash_ro;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO dash_ro;
    ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON SEQUENCES TO dash_ro;
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public FROM dash_ro;
    """)

    # core_rw: SELECT, INSERT, UPDATE, DELETE on instruments, candles; INSERT, SELECT on audit_log
    op.execute("""
    GRANT SELECT, INSERT, UPDATE, DELETE ON instruments, candles TO core_rw;
    GRANT SELECT, INSERT ON audit_log TO core_rw;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO core_rw;
    """)

    # risk_rw & exec_rw:
    op.execute("""
    GRANT SELECT ON instruments, candles TO risk_rw, exec_rw;
    GRANT SELECT, INSERT ON audit_log TO risk_rw, exec_rw;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO risk_rw, exec_rw;
    """)


def downgrade() -> None:
    # Revoke grants & drop trigger
    op.execute("DROP TRIGGER IF EXISTS trg_audit_log_immutable ON audit_log;")
    op.execute("DROP FUNCTION IF EXISTS prevent_audit_log_modifications();")

    # Drop tables
    op.drop_table('audit_log')
    op.drop_table('candles')
    op.drop_table('instruments')
