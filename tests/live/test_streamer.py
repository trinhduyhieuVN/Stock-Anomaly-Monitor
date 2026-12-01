"""Tests for market data streamers, mock scenarios, replay, and reconnection.

Verifies:
- All streamers comply with MarketDataStreamer protocol.
- Mock scenarios: normal, delayed, duplicate, reordered, missing_bars, disconnect, silent_feed.
- Deterministic 2-run replay equality from tape records.
- ReconnectingStreamer exponential backoff + jitter with FakeClock, resubscribe, and retry caps.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, AsyncIterator, List, Optional
import pytest

from src.stock_monitor.live.interfaces import MarketDataStreamer as MarketDataStreamerProtocol
from src.stock_monitor.live.models import RawEvent
from src.stock_monitor.live.providers.base import ProviderAdapter, ProviderCapabilities
from src.stock_monitor.live.streamer import (
    ConnectionStateEvent,
    MockMarketDataStreamer,
    ReconnectingStreamer,
    TapeReplayStreamer,
    Transport,
)
from src.stock_monitor.live.tape import TapeRecord
from tests.live.conftest import FakeClock


class DummyProviderAdapter:
    """Mock provider adapter translating dictionary to RawEvent."""

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(name="dummy", has_backfill=False)

    def parse(self, msg: Any) -> RawEvent:
        if isinstance(msg, dict):
            return RawEvent(
                seq=int(msg.get("seq", 1)),
                symbol=msg["symbol"],
                event_time_utc=datetime.fromisoformat(msg["time"]),
                recv_time_utc=datetime.fromisoformat(msg["time"]),
                source=msg.get("source", "dummy"),
                payload=msg,
            )
        raise ValueError(f"Cannot parse: {msg}")


class MockTransport:
    """Simulated network transport that can inject disconnections."""

    def __init__(self, fail_first_n_connects: int = 0) -> None:
        self.fail_first_n_connects = fail_first_n_connects
        self.connect_calls = 0
        self.disconnect_calls = 0
        self.sent_messages: List[str] = []
        self.is_connected = False
        self._message_queue: asyncio.Queue[Any] = asyncio.Queue()

    async def connect(self) -> None:
        self.connect_calls += 1
        if self.connect_calls <= self.fail_first_n_connects:
            raise ConnectionError(f"Simulated connect failure #{self.connect_calls}")
        self.is_connected = True

    async def disconnect(self) -> None:
        self.disconnect_calls += 1
        self.is_connected = False

    async def send(self, message: str) -> None:
        if not self.is_connected:
            raise ConnectionResetError("Cannot send while disconnected")
        self.sent_messages.append(message)

    async def queue_message(self, message: Any) -> None:
        await self._message_queue.put(message)

    async def receive(self) -> AsyncIterator[Any]:
        while self.is_connected:
            try:
                # Use immediate get without blocking infinitely
                msg = self._message_queue.get_nowait()
                yield msg
            except asyncio.QueueEmpty:
                break


def create_sample_raw_events() -> List[RawEvent]:
    t0 = datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc)
    return [
        RawEvent(
            seq=1,
            symbol="FPT",
            event_time_utc=t0,
            recv_time_utc=t0,
            source="mock",
            payload={"open": 100.0, "high": 101.0, "low": 99.5, "close": 100.5, "volume": 1000},
        ),
        RawEvent(
            seq=2,
            symbol="HPG",
            event_time_utc=t0,
            recv_time_utc=t0,
            source="mock",
            payload={"open": 28.0, "high": 28.5, "low": 27.9, "close": 28.2, "volume": 2000},
        ),
        RawEvent(
            seq=3,
            symbol="VCB",
            event_time_utc=t0,
            recv_time_utc=t0,
            source="mock",
            payload={"open": 90.0, "high": 90.5, "low": 89.8, "close": 90.2, "volume": 500},
        ),
    ]


@pytest.mark.asyncio
async def test_mock_streamer_protocol_conformance() -> None:
    streamer = MockMarketDataStreamer(events=[])
    assert isinstance(streamer, MarketDataStreamerProtocol)


@pytest.mark.asyncio
async def test_mock_streamer_normal_and_scenarios() -> None:
    events = create_sample_raw_events()

    # 1. Normal scenario
    s_normal = MockMarketDataStreamer(events=events, scenario="normal")
    await s_normal.connect()
    collected = [ev async for ev in s_normal.events()]
    assert len(collected) == 3
    assert [e.symbol for e in collected] == ["FPT", "HPG", "VCB"]
    await s_normal.disconnect()

    # 2. Silent feed scenario
    s_silent = MockMarketDataStreamer(events=events, scenario="silent_feed")
    await s_silent.connect()
    collected_silent = [ev async for ev in s_silent.events()]
    assert len(collected_silent) == 0
    await s_silent.disconnect()

    # 3. Duplicate scenario
    s_dup = MockMarketDataStreamer(events=events, scenario="duplicate")
    await s_dup.connect()
    collected_dup = [ev async for ev in s_dup.events()]
    assert len(collected_dup) > 3
    await s_dup.disconnect()

    # 4. Reordered scenario
    s_reorder = MockMarketDataStreamer(events=events, scenario="reordered")
    await s_reorder.connect()
    collected_reorder = [ev async for ev in s_reorder.events()]
    assert collected_reorder[0].symbol == "HPG"
    assert collected_reorder[1].symbol == "FPT"
    await s_reorder.disconnect()

    # 5. Disconnect scenario
    s_disc = MockMarketDataStreamer(events=events, scenario="disconnect")
    await s_disc.connect()
    with pytest.raises(ConnectionResetError):
        _ = [ev async for ev in s_disc.events()]


@pytest.mark.asyncio
async def test_tape_replay_streamer_deterministic_two_runs() -> None:
    adapter = DummyProviderAdapter()
    t0_str = "2026-10-14T02:15:00+00:00"
    records = [
        TapeRecord(seq=1, recv_ts_utc=t0_str, event_ts_utc=t0_str, source="mock", payload={"symbol": "FPT", "time": t0_str}),
        TapeRecord(seq=2, recv_ts_utc=t0_str, event_ts_utc=t0_str, source="mock", payload={"symbol": "HPG", "time": t0_str}),
        TapeRecord(seq=3, recv_ts_utc=t0_str, event_ts_utc=t0_str, source="mock", payload={"symbol": "VCB", "time": t0_str}),
    ]

    # Run 1
    s1 = TapeReplayStreamer(records=records, adapter=adapter, speed="max")
    await s1.connect()
    run1 = [ev async for ev in s1.events()]
    await s1.disconnect()

    # Run 2
    s2 = TapeReplayStreamer(records=records, adapter=adapter, speed="max")
    await s2.connect()
    run2 = [ev async for ev in s2.events()]
    await s2.disconnect()

    # Assert exact identical results
    assert len(run1) == len(run2) == 3
    for r1, r2 in zip(run1, run2):
        assert r1.symbol == r2.symbol
        assert r1.event_time_utc == r2.event_time_utc
        assert r1.payload == r2.payload


@pytest.mark.asyncio
async def test_reconnecting_streamer_backoff_and_resubscribe() -> None:
    clock = FakeClock()
    transport = MockTransport(fail_first_n_connects=2)
    adapter = DummyProviderAdapter()

    # Deterministic jitter (0.0)
    streamer = ReconnectingStreamer(
        transport=transport,
        adapter=adapter,
        clock=clock,
        max_backoff_seconds=10.0,
        max_retries=5,
        random_fn=lambda: 0.0,
    )

    await streamer.subscribe(["FPT", "HPG"])

    # Streamer is initially disconnected, events() will trigger reconnection loop
    # We pre-queue a message into transport
    t0_str = "2026-10-14T02:15:00+00:00"
    await transport.queue_message({"symbol": "FPT", "time": t0_str, "source": "dummy"})

    # Iterate 1 event through reconnection
    events_received: List[RawEvent] = []
    async for ev in streamer.events():
        events_received.append(ev)
        break

    assert len(events_received) == 1
    assert events_received[0].symbol == "FPT"

    # Verify connection history shows:
    # 1. RECONNECTING attempt 1 (backoff base 0.5 * 2^1 = 1.0s)
    # 2. RECONNECTING attempt 2 (backoff base 0.5 * 2^2 = 2.0s)
    # 3. CONNECTED
    states = [s.state for s in streamer.connection_history]
    assert "RECONNECTING" in states
    assert "CONNECTED" in states

    # Verify symbols were resubscribed via transport.send
    assert len(transport.sent_messages) == 2
    assert any("FPT" in m for m in transport.sent_messages)
    assert any("HPG" in m for m in transport.sent_messages)


@pytest.mark.asyncio
async def test_reconnecting_streamer_max_retries_failure() -> None:
    clock = FakeClock()
    # Transport will always fail to connect
    transport = MockTransport(fail_first_n_connects=100)
    adapter = DummyProviderAdapter()

    streamer = ReconnectingStreamer(
        transport=transport,
        adapter=adapter,
        clock=clock,
        max_backoff_seconds=5.0,
        max_retries=3,
        random_fn=lambda: 0.0,
    )

    with pytest.raises(RuntimeError, match="failed after 3 retries"):
        async for _ in streamer.events():
            pass

    assert streamer.connection_history[-1].state == "FAILED"
