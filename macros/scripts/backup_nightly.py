#!/usr/bin/env python3
"""
scripts/backup_nightly.py — Nightly PostgreSQL backup with 7-day retention and restore testing.

Capabilities:
1. Automated pg_dump of production database 'macros' to compressed .sql.gz file.
2. 7-day rolling retention policy (deletes dumps older than 7 days).
3. Optional/Automated restore verification into isolated test database 'macros_restore_test'.
4. Can run directly on host or inside docker container / cron.

Usage:
  python scripts/backup_nightly.py [--verify-restore]
"""

from __future__ import annotations

import argparse
import gzip
import logging
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("backup_nightly")

BACKUP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "backups")
RETENTION_DAYS = 7


def run_pg_dump(output_gz_path: str, container_name: str = "macros-postgres-1") -> int:
    """Run pg_dump inside postgres container and write gzipped output to disk."""
    logger.info("Starting pg_dump of database 'macros' from container '%s'...", container_name)
    t0 = time.time()
    
    cmd = ["docker", "exec", container_name, "pg_dump", "-U", "macros", "-d", "macros"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    with gzip.open(output_gz_path, "wb") as gz_out:
        shutil.copyfileobj(proc.stdout, gz_out)

    stderr = proc.stderr.read().decode("utf-8")
    proc.wait()

    if proc.returncode != 0:
        logger.error("pg_dump failed with return code %d: %s", proc.returncode, stderr)
        if os.path.exists(output_gz_path):
            os.remove(output_gz_path)
        raise RuntimeError(f"pg_dump failed: {stderr}")

    duration = time.time() - t0
    size_bytes = os.path.getsize(output_gz_path)
    logger.info("Backup completed successfully in %.2fs: %s (%d bytes / %.2f MB)",
                duration, output_gz_path, size_bytes, size_bytes / (1024 * 1024))
    return size_bytes


def enforce_retention(backup_dir: str = BACKUP_DIR, retention_days: int = RETENTION_DAYS) -> list[str]:
    """Delete backups older than retention_days."""
    now = time.time()
    cutoff = now - (retention_days * 86400)
    deleted = []

    if not os.path.exists(backup_dir):
        return deleted

    for fname in os.listdir(backup_dir):
        if fname.startswith("macros_backup_") and (fname.endswith(".sql.gz") or fname.endswith(".sql")):
            fpath = os.path.join(backup_dir, fname)
            mtime = os.path.getmtime(fpath)
            if mtime < cutoff:
                logger.info("Retention policy: deleting expired backup file %s (age: %.1f days)",
                            fname, (now - mtime) / 86400)
                os.remove(fpath)
                deleted.append(fname)

    return deleted


def verify_restore(backup_gz_path: str, container_name: str = "macros-postgres-1") -> bool:
    """Verify that backup can be cleanly restored into temporary database 'macros_restore_test'."""
    test_db = "macros_restore_test"
    logger.info("Verifying backup restore integrity into '%s'...", test_db)
    t0 = time.time()

    # Drop existing test db if any and create fresh
    subprocess.run(["docker", "exec", "-i", container_name, "psql", "-U", "macros", "-d", "postgres", "-c", f"DROP DATABASE IF EXISTS {test_db};"], check=True)
    subprocess.run(["docker", "exec", "-i", container_name, "psql", "-U", "macros", "-d", "postgres", "-c", f"CREATE DATABASE {test_db};"], check=True)

    # Decompress and stream into psql
    restore_cmd = ["docker", "exec", "-i", container_name, "psql", "-U", "macros", "-d", test_db, "-q"]
    restore_proc = subprocess.Popen(restore_cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    with gzip.open(backup_gz_path, "rb") as gz_in:
        shutil.copyfileobj(gz_in, restore_proc.stdin)
    
    stdout, stderr = restore_proc.communicate()

    if restore_proc.returncode != 0:
        logger.error("Restore verification failed (code %d): %s", restore_proc.returncode, stderr.decode())
        return False

    # Check table counts
    check_sql = """
    SELECT 'candles' AS tbl, count(*) FROM candles
    UNION ALL SELECT 'positions', count(*) FROM positions
    UNION ALL SELECT 'orders', count(*) FROM orders
    UNION ALL SELECT 'equity_snapshots', count(*) FROM equity_snapshots;
    """
    res = subprocess.run(
        ["docker", "exec", "-i", container_name, "psql", "-U", "macros", "-d", test_db, "-c", check_sql],
        capture_output=True, text=True, check=True
    )
    logger.info("Restore verification query results:\n%s", res.stdout.strip())

    # Cleanup test db
    subprocess.run(["docker", "exec", "-i", container_name, "psql", "-U", "macros", "-d", "postgres", "-c", f"DROP DATABASE {test_db};"], check=True)

    logger.info("Verification passed in %.2fs. Temporary database '%s' dropped.", time.time() - t0, test_db)
    return True


def main():
    parser = argparse.ArgumentParser(description="Macros Nightly Backup & Retention Script")
    parser.add_argument("--verify-restore", action="store_true", default=True, help="Test restore immediately after backup")
    parser.add_argument("--container", default="macros-postgres-1", help="Postgres container name")
    args = parser.parse_args()

    os.makedirs(BACKUP_DIR, exist_ok=True)
    ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_file = os.path.join(BACKUP_DIR, f"macros_backup_{ts_str}.sql.gz")

    try:
        run_pg_dump(backup_file, container_name=args.container)
        deleted = enforce_retention(BACKUP_DIR, RETENTION_DAYS)
        logger.info("Retention check complete. Expired backups pruned: %d", len(deleted))

        if args.verify_restore:
            success = verify_restore(backup_file, container_name=args.container)
            if not success:
                logger.error("Restore verification check failed!")
                sys.exit(1)
            logger.info("✅ All backup and restore verification checks passed.")

    except Exception as exc:
        logger.exception("Fatal backup error: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
