import subprocess
import os
import sys

os.makedirs("backups", exist_ok=True)
dump_file = "backups/macros_prod_20261125_pre_phase4e.sql"

print(f"1. Taking pg_dump of prod to {dump_file}...")
with open(dump_file, "w", encoding="utf-8") as f:
    res = subprocess.run(["docker", "exec", "macros-postgres-1", "pg_dump", "-U", "macros", "-d", "macros"], stdout=f, check=True)

size = os.path.getsize(dump_file)
print(f"Dump completed successfully. File size: {size} bytes.")

print("2. Recreating scratch DB macros_scratch...")
subprocess.run(["docker", "exec", "-i", "macros-postgres-1", "psql", "-U", "macros", "-d", "postgres", "-c", "DROP DATABASE IF EXISTS macros_scratch;"], check=True)
subprocess.run(["docker", "exec", "-i", "macros-postgres-1", "psql", "-U", "macros", "-d", "postgres", "-c", "CREATE DATABASE macros_scratch;"], check=True)

print("3. Restoring dump into scratch DB...")
with open(dump_file, "r", encoding="utf-8") as f:
    res = subprocess.run(["docker", "exec", "-i", "macros-postgres-1", "psql", "-U", "macros", "-d", "macros_scratch", "-q"], stdin=f, capture_output=True, text=True)
    if res.returncode != 0:
        print("Restore stderr:", res.stderr)
        sys.exit(res.returncode)

print("4. Verifying scratch DB counts...")
verify_sql = """
SELECT count(*) AS scratch_candles FROM candles;
SELECT count(*) AS scratch_positions FROM positions;
SELECT count(*) AS scratch_orders FROM orders;
SELECT count(*) AS scratch_equity_snapshots FROM equity_snapshots;
"""
res = subprocess.run(["docker", "exec", "-i", "macros-postgres-1", "psql", "-U", "macros", "-d", "macros_scratch", "-c", verify_sql], capture_output=True, text=True, check=True)
print(res.stdout)
