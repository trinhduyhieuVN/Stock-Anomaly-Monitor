"""Tests for Raw Market Data Tape (TapeWriter & TapeReader).

Verifies:
- Round-trip write and read preservation of payload and metadata.
- Monotonic sequence numbering across writer restarts.
- Automatic compression on day close.
- Tolerance to corrupted/empty lines.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
import pytest

from src.stock_monitor.live.tape import TapeReader, TapeRecord, TapeWriter
from tests.live.conftest import FakeClock


def test_tape_write_and_read_roundtrip(tmp_path: Path) -> None:
    tape_dir = tmp_path / "tape"
    clock = FakeClock(datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc))
    writer = TapeWriter(base_dir=tape_dir, source="test_feed", fsync_every_n=1, clock=clock)

    # Write 3 events
    rec1 = writer.write(
        event_ts_utc=datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc),
        payload={"symbol": "FPT", "price": 130.5, "volume": 1000},
    )
    rec2 = writer.write(
        event_ts_utc=datetime(2026, 10, 14, 2, 16, 0, tzinfo=timezone.utc),
        payload={"symbol": "HPG", "price": 28.5, "volume": 5000},
    )
    rec3 = writer.write(
        event_ts_utc=datetime(2026, 10, 14, 2, 17, 0, tzinfo=timezone.utc),
        payload={"symbol": "VCB", "price": 92.0, "volume": 800},
    )
    writer.close(compress=False)

    tape_path = writer.get_tape_path(date(2026, 10, 14))
    assert tape_path.exists()

    records = TapeReader.read_records(tape_path)
    assert len(records) == 3
    assert records[0].seq == 1
    assert records[0].payload["symbol"] == "FPT"
    assert records[1].seq == 2
    assert records[1].payload["symbol"] == "HPG"
    assert records[2].seq == 3
    assert records[2].payload["symbol"] == "VCB"


def test_tape_resumes_seq_on_restart(tmp_path: Path) -> None:
    tape_dir = tmp_path / "tape"
    clock = FakeClock(datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc))

    # First session writes 2 records
    w1 = TapeWriter(base_dir=tape_dir, source="test_feed", clock=clock)
    w1.write(clock.now_utc(), {"msg": 1})
    w1.write(clock.now_utc(), {"msg": 2})
    w1.close(compress=False)

    # Second session restarts on same day
    w2 = TapeWriter(base_dir=tape_dir, source="test_feed", clock=clock)
    rec3 = w2.write(clock.now_utc(), {"msg": 3})
    assert rec3.seq == 3
    w2.close(compress=False)

    records = TapeReader.read_day(tape_dir, date(2026, 10, 14), "test_feed")
    assert [r.seq for r in records] == [1, 2, 3]


def test_tape_compression_and_gz_reading(tmp_path: Path) -> None:
    tape_dir = tmp_path / "tape"
    clock = FakeClock(datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc))
    writer = TapeWriter(base_dir=tape_dir, source="feed_compressed", clock=clock)
    writer.write(clock.now_utc(), {"symbol": "VNM", "val": 42})
    writer.close(compress=True)

    uncompressed_path = writer.get_tape_path(date(2026, 10, 14))
    compressed_path = uncompressed_path.with_suffix(".jsonl.gz")

    assert not uncompressed_path.exists()
    assert compressed_path.exists()

    # TapeReader automatically reads .jsonl.gz
    records = TapeReader.read_records(compressed_path)
    assert len(records) == 1
    assert records[0].payload["symbol"] == "VNM"


def test_tape_corrupted_line_tolerance(tmp_path: Path) -> None:
    tape_file = tmp_path / "corrupted.jsonl"
    with open(tape_file, "w", encoding="utf-8") as f:
        f.write('{"seq":1,"recv_ts_utc":"2026-10-14T00:00:00+00:00","event_ts_utc":"2026-10-14T00:00:00+00:00","source":"s","payload":{"a":1}}\n')
        f.write('NOT_A_VALID_JSON_LINE\n')
        f.write('\n')  # empty line
        f.write('{"seq":2,"recv_ts_utc":"2026-10-14T00:01:00+00:00","event_ts_utc":"2026-10-14T00:01:00+00:00","source":"s","payload":{"a":2}}\n')

    records = TapeReader.read_records(tape_file)
    assert len(records) == 2
    assert [r.seq for r in records] == [1, 2]
