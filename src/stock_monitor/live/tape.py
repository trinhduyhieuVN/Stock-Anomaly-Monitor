"""Append-only Raw Market Data Tape for deterministic replay and recovery.

Following CONTRACT.md & Architecture v2:
- Single-writer append-only JSONL format: .local/live/tape/YYYY-MM-DD/<source>.jsonl.
- Each line preserves: seq, recv_ts_utc, event_ts_utc, source, and raw payload verbatim.
- Configurable fsync policy to guarantee persistence across crashes.
- Automatic daily rotation and optional gzip compression.
- TapeReader guarantees strictly ordered replay by seq.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
import gzip
import json
import logging
import os
from pathlib import Path
import shutil
from typing import Any, Dict, Iterator, List, Optional, TextIO

from .interfaces import Clock

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TapeRecord:
    seq: int
    recv_ts_utc: str
    event_ts_utc: str
    source: str
    payload: Dict[str, Any]

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, line: str) -> TapeRecord:
        data = json.loads(line)
        return cls(
            seq=int(data["seq"]),
            recv_ts_utc=str(data["recv_ts_utc"]),
            event_ts_utc=str(data["event_ts_utc"]),
            source=str(data["source"]),
            payload=data["payload"],
        )


class TapeWriter:
    """Single-writer append-only tape recorder."""

    def __init__(
        self,
        base_dir: Path | str,
        source: str,
        fsync_every_n: int = 1,
        clock: Optional[Clock] = None,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.source = source
        self.fsync_every_n = fsync_every_n
        self.clock = clock

        self._seq: int = 0
        self._current_date: Optional[date] = None
        self._file: Optional[TextIO] = None
        self._unflushed_count: int = 0

    def _now_utc(self) -> datetime:
        if self.clock is not None:
            return self.clock.now_utc()
        return datetime.now(timezone.utc)

    def _ensure_file_for_date(self, target_date: date) -> None:
        if self._current_date == target_date and self._file is not None:
            return

        if self._file is not None:
            old_path = self.get_tape_path(self._current_date)
            self._close_file()
            # Compress previous day tape on date rollover
            self._compress_tape(old_path)

        self._current_date = target_date
        tape_path = self.get_tape_path(target_date)
        tape_path.parent.mkdir(parents=True, exist_ok=True)

        # If file already exists (e.g. restart), resume sequence number
        if tape_path.exists():
            self._resume_seq_from_file(tape_path)

        self._file = open(tape_path, "a", encoding="utf-8", buffering=1)

    def _resume_seq_from_file(self, path: Path) -> None:
        last_seq = 0
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        try:
                            rec = TapeRecord.from_json(line)
                            last_seq = max(last_seq, rec.seq)
                        except Exception:
                            continue
        except Exception as e:
            logger.warning("Could not read existing tape to resume sequence: %s", e)
        self._seq = last_seq

    def get_tape_path(self, target_date: Optional[date] = None) -> Path:
        d = target_date or (self._current_date or self._now_utc().date())
        return self.base_dir / d.isoformat() / f"{self.source}.jsonl"

    def write(
        self,
        event_ts_utc: datetime,
        payload: Dict[str, Any],
        recv_ts_utc: Optional[datetime] = None,
    ) -> TapeRecord:
        """Append a raw market data event to the tape."""
        recv_dt = recv_ts_utc or self._now_utc()
        if recv_dt.tzinfo is None:
            recv_dt = recv_dt.replace(tzinfo=timezone.utc)
        if event_ts_utc.tzinfo is None:
            event_ts_utc = event_ts_utc.replace(tzinfo=timezone.utc)

        self._ensure_file_for_date(recv_dt.date())

        self._seq += 1
        record = TapeRecord(
            seq=self._seq,
            recv_ts_utc=recv_dt.isoformat(),
            event_ts_utc=event_ts_utc.isoformat(),
            source=self.source,
            payload=payload,
        )

        assert self._file is not None
        self._file.write(record.to_json() + "\n")
        self._unflushed_count += 1

        if self.fsync_every_n > 0 and self._unflushed_count >= self.fsync_every_n:
            self.flush()

        return record

    def write_event(self, event: Any) -> TapeRecord:
        """Append a RawEvent directly to tape."""
        payload = dict(event.payload)
        payload.setdefault("symbol", event.symbol)
        return self.write(
            event_ts_utc=event.event_time_utc,
            payload=payload,
            recv_ts_utc=event.recv_time_utc,
        )

    def flush(self) -> None:
        """Flush and fsync current file buffer."""
        if self._file is not None and not self._file.closed:
            self._file.flush()
            try:
                os.fsync(self._file.fileno())
            except (OSError, ValueError):
                pass
            self._unflushed_count = 0

    def _close_file(self) -> None:
        if self._file is not None and not self._file.closed:
            self.flush()
            self._file.close()
            self._file = None

    def _compress_tape(self, jsonl_path: Path) -> None:
        if not jsonl_path.exists():
            return
        gz_path = jsonl_path.with_suffix(".jsonl.gz")
        try:
            with open(jsonl_path, "rb") as f_in, gzip.open(gz_path, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            jsonl_path.unlink()
            logger.info("Compressed completed tape to %s", gz_path)
        except Exception as e:
            logger.error("Failed to compress tape %s: %s", jsonl_path, e)

    def close(self, compress: bool = False) -> None:
        """Flush and close tape writer, optionally compressing."""
        old_path = self.get_tape_path(self._current_date) if self._current_date else None
        self._close_file()
        if compress and old_path and old_path.exists():
            self._compress_tape(old_path)


class TapeReader:
    """Reader for replaying recorded market data tape files in strict seq order."""

    @staticmethod
    def read_records(tape_path: Path | str) -> List[TapeRecord]:
        """Read all records from a .jsonl or .jsonl.gz file in strict seq order."""
        path = Path(tape_path)
        if not path.exists():
            # Check if .gz exists
            if not path.suffix.endswith(".gz"):
                gz_path = path.with_suffix(path.suffix + ".gz")
                if gz_path.exists():
                    path = gz_path
                else:
                    raise FileNotFoundError(f"Tape file not found: {tape_path}")
            else:
                raise FileNotFoundError(f"Tape file not found: {tape_path}")

        records: List[TapeRecord] = []
        is_gz = path.name.endswith(".gz")

        open_fn = gzip.open if is_gz else open
        with open_fn(path, "rt", encoding="utf-8") as f:
            for line_no, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    records.append(TapeRecord.from_json(line))
                except Exception as e:
                    logger.warning("Corrupted line %d in %s: %s", line_no, path, e)

        # Ensure strict sort by sequence number
        records.sort(key=lambda r: r.seq)
        return records

    @classmethod
    def read_day(
        cls,
        base_dir: Path | str,
        target_date: date,
        source: str,
    ) -> List[TapeRecord]:
        """Read records for a specific date and source."""
        base = Path(base_dir)
        day_dir = base / target_date.isoformat()
        jsonl = day_dir / f"{source}.jsonl"
        gz = day_dir / f"{source}.jsonl.gz"
        if jsonl.exists():
            return cls.read_records(jsonl)
        elif gz.exists():
            return cls.read_records(gz)
        return []

    @classmethod
    def read_all_from_directory(cls, dir_path: Path | str) -> List[TapeRecord]:
        """Read all records from a directory (or single file) ordered by seq."""
        path = Path(dir_path)
        if path.is_file():
            return cls.read_records(path)
        all_records: List[TapeRecord] = []
        for file_path in sorted(path.rglob("*.jsonl*")):
            if file_path.is_file():
                all_records.extend(cls.read_records(file_path))
        all_records.sort(key=lambda r: r.seq)
        return all_records
