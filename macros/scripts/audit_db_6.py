import sys; sys.path.insert(0,'/app')
import asyncio

async def q():
    import asyncpg, os
    dsn = os.environ.get('DATABASE_URL', 'postgresql://postgres:postgres@postgres:5432/macros')
    conn = await asyncpg.connect(dsn)

    # Check proposals table columns
    cols = await conn.fetch(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='proposals' ORDER BY ordinal_position"
    )
    col_names = [r['column_name'] for r in cols]
    print('proposals columns:', col_names)

    # Fetch rows - include source if it exists
    if 'source' in col_names:
        rows = await conn.fetch(
            'SELECT id, created_at, symbol, strategy, source FROM proposals ORDER BY created_at'
        )
    else:
        rows = await conn.fetch(
            'SELECT id, created_at, symbol, strategy FROM proposals ORDER BY created_at'
        )

    print(f'Row count: {len(rows)}')
    for r in rows:
        print(dict(r))

    await conn.close()

asyncio.run(q())
