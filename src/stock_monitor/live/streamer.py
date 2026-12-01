"""Market data streaming providers, mock sources, tape replayers, and reconnecting transports.

Following CONTRACT.md & Architecture v2:
- MockMarketDataStreamer for deterministic offline testing of anomalies, delays, drops, duplicates, and silent feed.
- TapeReplayStreamer for bit-exact replay from recorded JSONL tape files.
- ReconnectingStreamer with exponential backoff + jitter, heartbeat monitoring, and resubscribe.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import random
from typing import Any, AsyncIterator, Callable, List, Optional, Protocol, Sequence, Set, runtime_checkable

from .interfaces import Clock, MarketDataStreamer
from .models import RawEvent
from .providers.base import ProviderAdapter
from .tape import TapeReader, TapeRecord

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ConnectionStateEvent:
    state: str  # "CONNECTING", "CONNECTED", "DISCONNECTED", "RECONNECTING", "FAILED"
    timestamp_utc: datetime
    attempt: int = 0
    message: str = ""


@runtime_checkable
class Transport(Protocol):
    """Low-level socket/websocket transport protocol for ReconnectingStreamer."""
    async def connect(self) -> None:
        ...

    async def disconnect(self) -> None:
        ...

    async def send(self, message: str) -> None:
        ...

    def receive(self) -> AsyncIterator[str]:
        ...


class MockMarketDataStreamer:
    """Configurable synthetic streamer generating RawEvents for testing.

    Supported scenarios:
    - 'normal': emits events in strict chronological order.
    - 'delayed': injects artificial delays in delivery.
    - 'duplicate': duplicates certain events with identical payload.
    - 'reordered': swaps order of consecutive events.
    - 'missing_bars': skips specific events to simulate missing minutes.
    - 'disconnect': terminates stream abruptly mid-session.
    - 'silent_feed': connects successfully but never emits events.
    """

    def __init__(
        self,
        events: Optional[Sequence[RawEvent]] = None,
        scenario: str = "normal",
        clock: Optional[Clock] = None,
        symbols: Optional[Sequence[str]] = None,
    ) -> None:
        self._source_events: List[RawEvent] = list(events or [])
        self.scenario = scenario
        self.clock = clock
        self.subscribed_symbols: Set[str] = set(symbols or [])
        self.connected: bool = False

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def subscribe(self, symbols: Sequence[str]) -> None:
        self.subscribed_symbols.update(symbols)

    async def events(self) -> AsyncIterator[RawEvent]:
        if not self.connected:
            raise RuntimeError("Streamer is not connected")

        if self.scenario == "silent_feed":
            # Connected but completely silent
            return

        if not self._source_events:
            # Continuous live generator for interactive demo
            base_prices = {"FPT": 57000.0, "HPG": 20950.0, "SSI": 19950.0, "VCB": 56800.0}
            import random
            seq = 1
            while self.connected:
                now_utc = self.clock.now_utc() if self.clock else datetime.now(timezone.utc)
                syms = list(self.subscribed_symbols) or ["FPT", "HPG", "SSI", "VCB"]
                for sym in syms:
                    base = base_prices.get(sym, 50000.0)
                    price = round(base * (1.0 + random.uniform(-0.005, 0.005)), 1)
                    ev = RawEvent(
                        symbol=sym,
                        event_time_utc=now_utc,
                        recv_time_utc=now_utc,
                        source="mock_feed",
                        seq=seq,
                        payload={
                            "open": price,
                            "high": price * 1.002,
                            "low": price * 0.998,
                            "close": price,
                            "volume": random.randint(100, 2000),
                        },
                    )
                    seq += 1
                    yield ev
                if self.clock is not None:
                    await self.clock.sleep(5.0)
                else:
                    await asyncio.sleep(5.0)
            return

        evs = [e for e in self._source_events if not self.subscribed_symbols or e.symbol in self.subscribed_symbols]

        if self.scenario == "reordered" and len(evs) >= 2:
            # Swap adjacent elements
            evs = list(evs)
            evs[0], evs[1] = evs[1], evs[0]

        for idx, ev in enumerate(evs):
            if not self.connected:
                break

            if self.scenario == "missing_bars" and idx % 3 == 1:
                # Drop every 3rd event
                continue

            if self.scenario == "disconnect" and idx == 2:
                self.connected = False
                raise ConnectionResetError("Synthetic connection reset")

            yield ev

            if self.scenario == "duplicate" and idx % 2 == 0:
                # Emit duplicate
                yield ev

            if self.clock is not None and self.scenario == "delayed":
                await self.clock.sleep(0.1)

    stream = events


class TapeReplayStreamer:
    """Streamer replaying raw events from recorded TapeRecords."""

    def __init__(
        self,
        records: Sequence[TapeRecord],
        adapter: ProviderAdapter,
        clock: Optional[Clock] = None,
        speed: str = "max",  # "max" or "realtime"
    ) -> None:
        self.records = sorted(records, key=lambda r: r.seq)
        self.adapter = adapter
        self.clock = clock
        self.speed = speed
        self.connected = False
        self.subscribed_symbols: Set[str] = set()

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False

    async def subscribe(self, symbols: Sequence[str]) -> None:
        self.subscribed_symbols.update(symbols)

    async def events(self) -> AsyncIterator[RawEvent]:
        if not self.connected:
            raise RuntimeError("Streamer is not connected")

        last_event_ts: Optional[datetime] = None

        for rec in self.records:
            if not self.connected:
                break

            raw_ev = self.adapter.parse(rec.payload)
            if self.subscribed_symbols and raw_ev.symbol not in self.subscribed_symbols:
                continue

            if self.speed == "realtime" and self.clock is not None:
                if last_event_ts is not None:
                    delta_sec = (raw_ev.event_time_utc - last_event_ts).total_seconds()
                    if delta_sec > 0:
                        await self.clock.sleep(delta_sec)
                last_event_ts = raw_ev.event_time_utc

            yield raw_ev


class ReconnectingStreamer:
    """Wraps a transport with exponential backoff, jitter, and automatic resubscribe."""

    def __init__(
        self,
        transport: Transport,
        adapter: ProviderAdapter,
        clock: Clock,
        max_backoff_seconds: float = 30.0,
        heartbeat_seconds: float = 30.0,
        max_retries: int = 5,
        random_fn: Callable[[], float] = random.random,
    ) -> None:
        self.transport = transport
        self.adapter = adapter
        self.clock = clock
        self.max_backoff_seconds = max_backoff_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.max_retries = max_retries
        self._random_fn = random_fn

        self.subscribed_symbols: Set[str] = set()
        self.connected = False
        self._running = True
        self._state_events: List[ConnectionStateEvent] = []

    def stop(self) -> None:
        self._running = False
        self.connected = False

    def _now(self) -> datetime:
        return self.clock.now_utc()

    def record_state(self, state: str, attempt: int = 0, message: str = "") -> ConnectionStateEvent:
        ev = ConnectionStateEvent(
            state=state,
            timestamp_utc=self._now(),
            attempt=attempt,
            message=message,
        )
        self._state_events.append(ev)
        return ev

    @property
    def connection_history(self) -> List[ConnectionStateEvent]:
        return list(self._state_events)

    async def connect(self) -> None:
        self.record_state("CONNECTING")
        await self.transport.connect()
        self.connected = True
        self.record_state("CONNECTED")

    async def disconnect(self) -> None:
        self.connected = False
        await self.transport.disconnect()
        self.record_state("DISCONNECTED")

    async def subscribe(self, symbols: Sequence[str]) -> None:
        self.subscribed_symbols.update(symbols)
        if self.connected:
            await self._send_subscriptions()

    async def _send_subscriptions(self) -> None:
        for sym in self.subscribed_symbols:
            await self.transport.send(f'{{"action":"subscribe","symbol":"{sym}"}}')

    def calculate_backoff(self, attempt: int) -> float:
        """Exponential backoff with jitter, capped at max_backoff_seconds."""
        base = min(self.max_backoff_seconds, 0.5 * (2 ** attempt))
        jitter = self._random_fn() * 0.5 * base
        return min(self.max_backoff_seconds, base + jitter)

    async def events(self) -> AsyncIterator[RawEvent]:
        """Stream events with transparent auto-reconnection and resubscription."""
        attempt = 0

        while self._running:
            if not self.connected:
                # Attempt reconnection
                if attempt >= self.max_retries:
                    self.record_state("FAILED", attempt=attempt, message="Max retries reached")
                    raise RuntimeError(f"Connection failed after {attempt} retries")

                attempt += 1
                backoff = self.calculate_backoff(attempt)
                self.record_state("RECONNECTING", attempt=attempt, message=f"Backing off {backoff:.2f}s")
                await self.clock.sleep(backoff)

                try:
                    await self.connect()
                    await self._send_subscriptions()
                    attempt = 0  # reset on successful connect
                except Exception as e:
                    logger.warning("Reconnection attempt %d failed: %s", attempt, e)
                    continue

            try:
                async for raw_msg in self.transport.receive():
                    raw_event = self.adapter.parse(raw_msg)
                    if not self.subscribed_symbols or raw_event.symbol in self.subscribed_symbols:
                        yield raw_event

                if not self._running:
                    break

                # If transport stream ended
                if not getattr(self.transport, "is_connected", True):
                    self.record_state("DISCONNECTED", attempt=attempt, message="Transport disconnected")
                    self.connected = False
                else:
                    await self.clock.sleep(0.05)
            except Exception as exc:
                logger.warning("Transport receive error: %s", exc)
                self.record_state("DISCONNECTED", attempt=attempt, message=str(exc))
                self.connected = False
                await self.transport.disconnect()
