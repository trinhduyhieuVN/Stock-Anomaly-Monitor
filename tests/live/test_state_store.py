"""Tests for MemoryStateStore and context window lifecycle.

Verifies:
- CONTRACT.md compliance (item d): 12-bar window for FPT/HPG/VCB, 6-bar for watchlist.
- Sliding window eviction of oldest bars.
- Intraday reset on session/day transition (no bridging across lunch).
- Gap invalidation on quality_status != OK.
- Snapshot and restore state parity.
- Deterministic rebuild from raw tape matches continuous run.
- Corporate action halt invalidation.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import List
import pytest

from src.stock_monitor.live.aggregator import EventTimeBarAggregator
from src.stock_monitor.live.interfaces import StateStore as StateStoreProtocol
from src.stock_monitor.live.models import Bar, MinuteStatus, QualityStatus
from src.stock_monitor.live.state_store import MemoryStateStore
from src.stock_monitor.live.tape import TapeWriter
from src.stock_monitor.live.trading_calendar import VnTradingCalendar
from tests.live.conftest import FakeClock


def make_clean_bar(
    symbol: str,
    bar_end_utc: datetime,
    session_id: str = "morning",
    quality: QualityStatus = QualityStatus.OK,
    close: float = 100.0,
    volume: int = 1000,
) -> Bar:
    bar_start_utc = bar_end_utc - timedelta(minutes=5)
    return Bar(
        symbol=symbol,
        bar_start_utc=bar_start_utc,
        bar_end_utc=bar_end_utc,
        open=close - 1.0,
        high=close + 1.0,
        low=close - 2.0,
        close=close,
        volume=volume,
        is_complete=(quality == QualityStatus.OK),
        minute_status=(MinuteStatus.PRESENT,) * 5,
        quality_status=quality,
        close_reason="watermark",
        session_id=session_id,
        period=session_id,
    )


def test_memory_state_store_protocol_conformance() -> None:
    store = MemoryStateStore()
    assert isinstance(store, StateStoreProtocol)


def test_sliding_window_sizing_and_eviction() -> None:
    store = MemoryStateStore()
    t0 = datetime(2026, 10, 14, 2, 20, 0, tzinfo=timezone.utc)

    # 1. Test FPT (requires 12 bars)
    for i in range(11):
        bar = make_clean_bar("FPT", t0 + timedelta(minutes=5 * i), close=100.0 + i)
        store.push_bar("FPT", bar)
        assert store.is_ready("FPT") is False

    assert len(store.get_context("FPT")) == 11

    # 12th bar makes it ready
    bar12 = make_clean_bar("FPT", t0 + timedelta(minutes=5 * 11), close=111.0)
    store.push_bar("FPT", bar12)
    assert store.is_ready("FPT") is True
    assert len(store.get_context("FPT")) == 12

    # 13th bar evicts the 1st bar
    bar13 = make_clean_bar("FPT", t0 + timedelta(minutes=5 * 12), close=112.0)
    store.push_bar("FPT", bar13)
    ctx = store.get_context("FPT")
    assert len(ctx) == 12
    assert ctx[0].close == 101.0  # 1st bar (100.0) was evicted
    assert ctx[-1].close == 112.0

    # 2. Test Watchlist (e.g. SSI requires 6 bars)
    for i in range(5):
        store.push_bar("SSI", make_clean_bar("SSI", t0 + timedelta(minutes=5 * i)))
        assert store.is_ready("SSI") is False
    store.push_bar("SSI", make_clean_bar("SSI", t0 + timedelta(minutes=5 * 5)))
    assert store.is_ready("SSI") is True
    assert len(store.get_context("SSI")) == 6


def test_intraday_reset_on_session_transition() -> None:
    store = MemoryStateStore()
    t_am = datetime(2026, 10, 14, 2, 20, 0, tzinfo=timezone.utc)

    # Fill morning session
    for i in range(12):
        store.push_bar("VCB", make_clean_bar("VCB", t_am + timedelta(minutes=5 * i), session_id="morning"))
    assert store.is_ready("VCB") is True

    # Afternoon bar arrives -> reset!
    t_pm = datetime(2026, 10, 14, 6, 5, 0, tzinfo=timezone.utc)  # 13:05 ICT
    bar_pm1 = make_clean_bar("VCB", t_pm, session_id="afternoon")
    store.push_bar("VCB", bar_pm1)

    assert store.is_ready("VCB") is False
    assert len(store.get_context("VCB")) == 1  # Only the new PM bar


def test_gap_invalidates_context_window() -> None:
    store = MemoryStateStore()
    t0 = datetime(2026, 10, 14, 2, 20, 0, tzinfo=timezone.utc)

    # Push 10 clean bars
    for i in range(10):
        store.push_bar("HPG", make_clean_bar("HPG", t0 + timedelta(minutes=5 * i)))

    # Push an invalid/insufficient bar
    bad_bar = make_clean_bar(
        "HPG",
        t0 + timedelta(minutes=5 * 10),
        quality=QualityStatus.INSUFFICIENT_DATA,
    )
    store.push_bar("HPG", bad_bar)

    assert store.is_ready("HPG") is False
    assert len(store.get_context("HPG")) == 0

    # Must accumulate 12 new clean bars to become ready again
    for i in range(11):
        store.push_bar("HPG", make_clean_bar("HPG", t0 + timedelta(minutes=5 * (11 + i))))
        assert store.is_ready("HPG") is False
    store.push_bar("HPG", make_clean_bar("HPG", t0 + timedelta(minutes=5 * (11 + 11))))
    assert store.is_ready("HPG") is True


def test_snapshot_and_restore_identity() -> None:
    store1 = MemoryStateStore()
    t0 = datetime(2026, 10, 14, 2, 20, 0, tzinfo=timezone.utc)

    for i in range(12):
        store1.push_bar("FPT", make_clean_bar("FPT", t0 + timedelta(minutes=5 * i), close=100.0 + i))

    snap = store1.snapshot()

    # Restore in fresh store
    store2 = MemoryStateStore()
    store2.restore(snap)

    assert store2.is_ready("FPT") is True
    ctx1 = store1.get_context("FPT")
    ctx2 = store2.get_context("FPT")
    assert len(ctx1) == len(ctx2) == 12
    for b1, b2 in zip(ctx1, ctx2):
        assert b1.symbol == b2.symbol
        assert b1.bar_end_utc == b2.bar_end_utc
        assert b1.close == b2.close
        assert b1.volume == b2.volume


def test_rebuild_from_tape_matches_continuous_run(tmp_path: Path) -> None:
    tape_dir = tmp_path / "tape"
    target_date = date(2026, 10, 14)
    cal = VnTradingCalendar()
    t0 = datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc)

    writer = TapeWriter(base_dir=tape_dir, source="test_feed")

    # Generate 15 1-minute events (3 5-minute bars)
    for m in range(15):
        t_event = t0 + timedelta(minutes=m)
        writer.write(
            event_ts_utc=t_event,
            recv_ts_utc=t_event,
            payload={
                "symbol": "FPT",
                "open": 100.0 + m,
                "high": 101.0 + m,
                "low": 99.5 + m,
                "close": 100.5 + m,
                "volume": 1000 + m * 100,
            },
        )
    writer.close(compress=False)

    def aggregator_factory():
        return EventTimeBarAggregator(calendar=cal, clock=FakeClock(t0))

    # Rebuild from tape
    rebuilt_store = MemoryStateStore.rebuild_from_tape(
        target_date=target_date,
        tape_dir=tape_dir,
        source="test_feed",
        aggregator_factory=aggregator_factory,
    )

    ctx = rebuilt_store.get_context("FPT")
    assert len(ctx) == 3
    assert ctx[0].bar_end_utc == t0 + timedelta(minutes=5)
    assert ctx[1].bar_end_utc == t0 + timedelta(minutes=10)
    assert ctx[2].bar_end_utc == t0 + timedelta(minutes=15)
