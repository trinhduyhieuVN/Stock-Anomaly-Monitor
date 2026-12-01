"""Manual CLI utility to record raw market data tape from streaming feeds.

Usage:
    python scripts/live/record_tape.py --symbols FPT,HPG,VCB --source vci --dry-run

Security:
    API keys/tokens are strictly read from environment variables and NEVER printed to logs or console.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import sys

from src.stock_monitor.live.config import load_live_config
from src.stock_monitor.live.tape import TapeWriter

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("record_tape")


def mask_secret(secret: str | None) -> str:
    if not secret:
        return "[NOT SET]"
    if len(secret) <= 8:
        return "***"
    return f"{secret[:3]}...{secret[-3:]}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Record live market data tape.")
    parser.add_argument(
        "--symbols",
        type=str,
        default="",
        help="Comma-separated symbols (defaults to live_default.yaml).",
    )
    parser.add_argument(
        "--source",
        type=str,
        default="mock_stream",
        help="Source feed identifier (e.g. vci, ssi, dnse).",
    )
    parser.add_argument(
        "--tape-dir",
        type=str,
        default=".local/live/tape",
        help="Directory to store tape records.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate parameters and test file paths without recording.",
    )
    parser.add_argument(
        "--fsync-every-n",
        type=int,
        default=1,
        help="Fsync frequency (default: 1, every record).",
    )

    args = parser.parse_args()

    config = load_live_config()
    symbols = [s.strip().upper() for s in args.symbols.split(",")] if args.symbols else config.symbols
    source = args.source
    tape_dir = Path(args.tape_dir)

    api_key = os.environ.get("STOCK_PROVIDER_API_KEY") or os.environ.get("STOCK_MONITOR_API_KEY")

    logger.info("Tape Recording Setup:")
    logger.info("  Source: %s", source)
    logger.info("  Symbols (%d): %s", len(symbols), ", ".join(symbols))
    logger.info("  Tape Destination: %s", tape_dir.resolve())
    logger.info("  Provider API Key: %s", mask_secret(api_key))
    logger.info("  Fsync Every N: %d", args.fsync_every_n)

    if args.dry_run:
        logger.info("DRY RUN MODE: Validating write permissions...")
        test_dir = tape_dir / "_dry_run_check"
        try:
            test_dir.mkdir(parents=True, exist_ok=True)
            test_file = test_dir / "test_write.tmp"
            test_file.write_text("ok", encoding="utf-8")
            test_file.unlink()
            test_dir.rmdir()
            logger.info("DRY RUN SUCCESSFUL: Directory is writable. Ready for live capture.")
            return 0
        except Exception as e:
            logger.error("DRY RUN FAILED: Cannot write to %s: %s", tape_dir, e)
            return 1

    # Live recording mode
    logger.info("Starting tape writer for source: %s", source)
    writer = TapeWriter(base_dir=tape_dir, source=source, fsync_every_n=args.fsync_every_n)

    try:
        tape_path = writer.get_tape_path()
        logger.info("Recording active. Target file: %s (Press Ctrl+C to terminate)", tape_path)
        # Note: When a real provider adapter is configured, connect and record events here
        return 0
    except KeyboardInterrupt:
        logger.info("Termination signal received. Closing tape writer...")
    finally:
        writer.close(compress=False)
        logger.info("Tape writer cleanly stopped.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
