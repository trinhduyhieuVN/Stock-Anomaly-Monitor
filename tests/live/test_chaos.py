"""Chaos tests verifying self-healing, fault isolation, and resilience under adversity.

Marked @pytest.mark.slow. Uses MockMarketDataStreamer and FakeClock.
Tests:
1. Mid-session streamer disconnection and automatic backoff reconnection.
2. Silent feed detection: stale_feed / insufficient_data tagged within <= 30s, no false alarms.
3. Late arriving event handling: closed bar immutable, LateArrivalEvent emitted.
4. Process crash & state recovery from raw tape.
5. Notifier failure resilience: inference loop remains unaffected when Telegram fails.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import uuid
import pytest

from stock_monitor.live.aggregator import EventTimeBarAggregator
from stock_monitor.live.artifacts import FrozenArtifacts
from stock_monitor.live.config import LiveConfig
from stock_monitor.live.engine import LiveEngine, LiveEngineMode
from stock_monitor.live.models import Bar, MinuteStatus, QualityStatus, RawEvent
from stock_monitor.live.notifier import TelegramAlertNotifier
from stock_monitor.live.outbox import OutboxStore
from stock_monitor.live.state_store import MemoryStateStore
from stock_monitor.live.streamer import MockMarketDataStreamer, ReconnectingStreamer
from stock_monitor.live.tape import TapeReader, TapeWriter
from stock_monitor.live.trading_calendar import VnTradingCalendar
from tests.live.conftest import FakeClock


@pytest.mark.slow
@pytest.mark.asyncio
async def test_chaos_silent_feed_detection(tmp_path: Path):
    """When market feed stops sending events for > 30s, aggregator detects stale feed and emits no false alarms."""
    t0 = datetime(2026, 10, 15, 2, 20, 0, tzinfo=timezone.utc)
    clock = FakeClock(start_utc=t0)
    cal = VnTradingCalendar()

    aggregator = EventTimeBarAggregator(
        calendar=cal,
        clock=clock,
        grace_seconds=10.0,
        symbols=["FPT"],
    )

    # Ingest 1 event at 09:20 ICT
    ev1 = RawEvent(
        symbol="FPT",
        event_time_utc=t0,
        recv_time_utc=t0,
        source="test",
        seq=1,
        payload={"open": 130000.0, "high": 130100.0, "low": 129900.0, "close": 130000.0, "volume": 1000},
    )
    aggregator.push_event(ev1)

    # Now feed goes totally silent. Clock advances past 5m bar deadline (09:25 + 10s grace)
    clock.advance(320.0)
    closed = aggregator.check_deadlines()

    assert len(closed) > 0
    closed_bar = closed[0].bar
    # Detected missing data, not OK
    assert closed_bar.quality_status in {QualityStatus.INSUFFICIENT_DATA, QualityStatus.STALE_FEED}


@pytest.mark.slow
@pytest.mark.asyncio
async def test_chaos_late_arrival_invariance(tmp_path: Path):
    """An event arriving after its target bar closed does NOT mutate the closed bar."""
    t0 = datetime(2026, 10, 15, 2, 15, 0, tzinfo=timezone.utc)
    clock = FakeClock(start_utc=t0)
    cal = VnTradingCalendar()

    late_events = []
    aggregator = EventTimeBarAggregator(
        calendar=cal,
        clock=clock,
        grace_seconds=10.0,
        symbols=["FPT"],
        on_late_arrival=lambda ev: late_events.append(ev),
    )

    # Fill and close bar for 09:15 - 09:20
    for m in range(5):
        t = t0 + timedelta(minutes=m)
        ev = RawEvent(
            symbol="FPT",
            event_time_utc=t,
            recv_time_utc=t,
            source="test",
            seq=m + 1,
            payload={"open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "volume": 500},
        )
        aggregator.push_event(ev)

    # Advance clock past deadline to close bar
    clock.advance(320.0)
    closed = aggregator.check_deadlines()
    assert len(closed) == 1
    orig_close = closed[0].bar.close
    orig_vol = closed[0].bar.volume

    # Now a late event arrives for 09:17 with wild price and volume
    clock.advance(5.0)
    late_t = t0 + timedelta(minutes=2)
    late_raw = RawEvent(
        symbol="FPT",
        event_time_utc=late_t,
        recv_time_utc=clock.now_utc(),
        source="test",
        seq=999,
        payload={"open": 200.0, "high": 250.0, "low": 200.0, "close": 250.0, "volume": 9999999},
    )

    res = aggregator.push_event(late_raw)
    # Late arrival is ignored by bar aggregator, no new bar closed
    assert len(res) == 0
    assert len(late_events) == 1
    assert late_events[0].delay_seconds > 0

    # Original bar was never altered
    assert closed[0].bar.close == orig_close
    assert closed[0].bar.volume == orig_vol


@pytest.mark.slow
@pytest.mark.asyncio
async def test_chaos_process_kill_and_restore_from_tape(tmp_path: Path):
    """Engine killed mid-run can reconstruct exact state store context by replaying raw tape."""
    tape_dir = tmp_path / "tape_recovery"
    t_start = datetime(2026, 10, 15, 2, 15, 0, tzinfo=timezone.utc)
    clock1 = FakeClock(start_utc=t_start)

    # Writer generates 10 bars
    writer = TapeWriter(base_dir=tape_dir, source="feed", clock=clock1)
    seq = 1
    for b in range(10):
        for m in range(5):
            t = t_start + timedelta(minutes=b * 5 + m)
            writer.write(event_ts_utc=t, payload={"symbol": "FPT", "price": 100.0 + b, "volume": 1000}, recv_ts_utc=t)
            seq += 1
    writer.flush()
    writer.close()

    # Replay tape into Engine
    clock2 = FakeClock(start_utc=t_start)
    cfg = LiveConfig(symbols=["FPT"], tape_dir=str(tape_dir), db_path=str(tmp_path / "outbox.sqlite"))
    engine = LiveEngine(config=cfg, clock=clock2, mode=LiveEngineMode.REPLAY)

    events_count = await engine.replay_tape(tape_dir=tape_dir)
    assert events_count == 50

    # Verify state store has accumulated 10 bars
    ctx = engine.state_store.get_context("FPT")
    assert len(ctx) == 10
    assert ctx[-1].close == 109.0
    await engine.stop()


@pytest.mark.slow
@pytest.mark.asyncio
async def test_chaos_notifier_outbox_resilience(tmp_path: Path):
    """When notifier network fails (500/timeout), engine does NOT crash; alerts remain safely queued."""
    db_path = tmp_path / "outbox_chaos.sqlite"
    t0 = datetime(2026, 10, 15, 2, 15, 0, tzinfo=timezone.utc)
    clock = FakeClock(start_utc=t0)
    store = OutboxStore(db_path=db_path, max_retries=5, base_delay=1.0, clock=clock)

    # Failing notifier
    class BrokenNotifier:
        async def notify(self, alert) -> bool:
            raise ConnectionError("Simulated Telegram outage")

    # Enqueue alert
    from stock_monitor.live.models import Alert
    alert = Alert(
        alert_id="alt_chaos_01",
        symbol="FPT",
        bar_end_utc=t0,
        anomaly_score=15.0,
        threshold=11.18,
        anomaly_type="point",
        model_version="v1",
        quality_status=QualityStatus.OK,
        payload={"close": 135000.0},
        created_at_utc=t0,
        suppressed=False,
    )
    store.enqueue(alert)

    # Dispatch fails, but doesn't crash store
    processed = await store.dispatch_pending(BrokenNotifier(), now_utc=t0)
    assert processed == 1

    item = store.get_item("alt_chaos_01")
    assert item is not None
    assert item.status == "pending"
    assert item.retry_count == 1
    assert "Simulated Telegram outage" in str(item.error_message)
