"""Nightly backup script for tape archives and SQLite databases.

Following LIVE-09:
- Compresses completed .jsonl tape files into .jsonl.gz.
- Backs up SQLite databases (live.db, outbox.sqlite) using sqlite3.Connection.backup()
  to guarantee zero lock contention and non-corrupt snapshots.
- Implements retention policy pruning backups older than N days (default: 90 days).
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import gzip
import logging
from pathlib import Path
import shutil
import sqlite3
import sys

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("backup_nightly")


def backup_sqlite(source_db: Path, target_db: Path) -> None:
    """Safely back up an active SQLite database using sqlite3 online backup API."""
    if not source_db.exists():
        logger.warning("Source database %s does not exist; skipping backup.", source_db)
        return

    target_db.parent.mkdir(parents=True, exist_ok=True)
    logger.info("Starting safe online backup: %s -> %s", source_db, target_db)

    # Use timeout and WAL read
    src_conn = sqlite3.connect(str(source_db), timeout=30.0)
    dst_conn = sqlite3.connect(str(target_db))

    try:
        src_conn.backup(dst_conn)
        logger.info("Successfully backed up SQLite database: %s", target_db)
    finally:
        dst_conn.close()
        src_conn.close()


def compress_tape_files(tape_dir: Path) -> int:
    """Compress any uncompressed .jsonl files in tape directory."""
    if not tape_dir.exists():
        return 0

    compressed_count = 0
    for jsonl_file in tape_dir.rglob("*.jsonl"):
        gz_file = jsonl_file.with_suffix(".jsonl.gz")
        if not gz_file.exists():
            logger.info("Compressing tape: %s -> %s", jsonl_file, gz_file)
            with open(jsonl_file, "rb") as f_in, gzip.open(gz_file, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            jsonl_file.unlink()
            compressed_count += 1

    return compressed_count


def prune_old_backups(backup_root: Path, retention_days: int) -> int:
    """Prune daily backup directories older than retention_days."""
    if not backup_root.exists():
        return 0

    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=retention_days)).date()
    pruned_count = 0

    for item in backup_root.iterdir():
        if item.is_dir():
            try:
                dir_date = date.fromisoformat(item.name)
                if dir_date < cutoff_date:
                    logger.info("Pruning expired backup directory: %s (< %s)", item, cutoff_date)
                    shutil.rmtree(item, ignore_errors=True)
                    pruned_count += 1
            except ValueError:
                # Not a YYYY-MM-DD directory
                continue

    return pruned_count


def run_backup(
    live_dir: Path,
    backup_root: Path,
    retention_days: int = 90,
) -> None:
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    dest_dir = backup_root / today_str
    dest_dir.mkdir(parents=True, exist_ok=True)

    logger.info("Starting nightly backup to %s...", dest_dir)

    # 1. Compress tape files
    tape_src = live_dir / "tape"
    compressed = compress_tape_files(tape_src)
    logger.info("Compressed %d tape files.", compressed)

    # 2. Copy compressed tapes to backup destination
    if tape_src.exists():
        tape_dst = dest_dir / "tape"
        shutil.copytree(tape_src, tape_dst, dirs_exist_ok=True)
        logger.info("Copied tape archives to %s", tape_dst)

    # 3. Safe SQLite database backups
    for db_name in ("live.db", "outbox.sqlite", "review_journal.sqlite"):
        db_path = live_dir / db_name
        if db_path.exists():
            backup_sqlite(db_path, dest_dir / db_name)

    # 4. Prune old backups
    pruned = prune_old_backups(backup_root, retention_days)
    logger.info("Pruned %d expired backup directories (retention: %d days).", pruned, retention_days)
    logger.info("Nightly backup finished successfully.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Nightly backup for Live Anomaly Monitor")
    parser.add_argument(
        "--live-dir",
        type=str,
        default=".local/live",
        help="Path to .local/live directory",
    )
    parser.add_argument(
        "--backup-dir",
        type=str,
        default=".local/backups",
        help="Destination directory for backups",
    )
    parser.add_argument(
        "--retention-days",
        type=int,
        default=90,
        help="Number of days to keep backups (default: 90)",
    )
    args = parser.parse_args()

    run_backup(
        live_dir=Path(args.live_dir),
        backup_root=Path(args.backup_dir),
        retention_days=args.retention_days,
    )


if __name__ == "__main__":
    main()
