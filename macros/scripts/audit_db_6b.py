import sys; sys.path.insert(0,'/app')
import os
import psycopg
import re

raw_dsn = os.environ.get('DATABASE_URL', 'postgresql://postgres:postgres@postgres:5432/macros')
# Strip SQLAlchemy driver prefix if present (e.g. postgresql+psycopg:// -> postgresql://)
dsn = re.sub(r'\+[^:]+://', '://', raw_dsn)
print(f'Connecting with DSN scheme: {dsn.split("@")[0].split("//")[0]}://<creds>@{dsn.split("@")[-1]}')

with psycopg.connect(dsn) as conn:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='proposals' ORDER BY ordinal_position"
        )
        col_names = [r[0] for r in cur.fetchall()]
        print('proposals columns:', col_names)

        if 'source' in col_names:
            cur.execute('SELECT id, created_at, symbol, strategy, source FROM proposals ORDER BY created_at')
        else:
            cur.execute('SELECT id, created_at, symbol, strategy FROM proposals ORDER BY created_at')

        rows = cur.fetchall()
        print(f'Row count: {len(rows)}')
        for r in rows:
            print(r)
