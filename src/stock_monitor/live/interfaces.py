"""Abstract base classes and Protocols for live monitor components.

Following CONTRACT.md: All interactions are dependency-injected and testable offline.
Protocols are marked @runtime_checkable to allow isinstance() assertion.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import AsyncIterator, Dict, List, Optional, Protocol, Sequence, Tuple, runtime_checkable

from .models import Alert, Bar, BarClosedEvent, RawEvent, ScoreResult


@runtime_checkable
class Clock(Protocol):
    """Time provider protocol for testability without real wall-clock sleep."""
    def now_utc(self) -> datetime:
        ...

    async def sleep(self, seconds: float) -> None:
        ...


class SystemClock:
    """Standard system clock implementation satisfying Clock protocol."""
    def now_utc(self) -> datetime:
        from datetime import timezone
        return datetime.now(timezone.utc)

    async def sleep(self, seconds: float) -> None:
        import asyncio
        await asyncio.sleep(seconds)



@runtime_checkable
class TradingCalendar(Protocol):
    """Trading calendar protocol managing Vietnamese exchange sessions and holidays."""
    def is_trading_day(self, dt: datetime | Any) -> bool:
        ...

    def sessions(self, dt: datetime | Any) -> List[Tuple[datetime, datetime]]:
        ...

    def bar_boundaries(self, dt: datetime | Any) -> List[datetime]:
        ...

    def next_bar_end(self, ts: datetime) -> Optional[datetime]:
        ...

    def session_of(self, ts: datetime) -> Optional[str]:
        ...


@runtime_checkable
class MarketDataStreamer(Protocol):
    """Streaming source for incoming market data (raw 1m bars or ticks)."""
    async def connect(self) -> None:
        ...

    async def disconnect(self) -> None:
        ...

    async def subscribe(self, symbols: Sequence[str]) -> None:
        ...

    def events(self) -> AsyncIterator[RawEvent]:
        ...


@runtime_checkable
class BarAggregator(Protocol):
    """Event-time aggregator converting raw 1m/tick events into closed 5m bars."""
    def process_event(self, event: RawEvent) -> List[BarClosedEvent]:
        ...

    def advance_watermark(self, watermark: datetime) -> List[BarClosedEvent]:
        ...

    def flush(self) -> List[BarClosedEvent]:
        ...


@runtime_checkable
class StateStore(Protocol):
    """In-memory sliding window manager maintaining 12 past bars per symbol."""
    def push_bar(self, symbol: str, bar: Bar) -> None:
        ...

    def get_context(self, symbol: str) -> List[Bar]:
        ...

    def is_ready(self, symbol: str) -> bool:
        ...

    def invalidate(self, symbol: str, reason: str) -> None:
        ...


@runtime_checkable
class InferenceEngine(Protocol):
    """Inference worker scoring closed bars using frozen model weights."""
    def score(self, batch: Sequence[Tuple[str, Sequence[Bar], Bar]]) -> List[ScoreResult]:
        ...


@runtime_checkable
class AlertNotifier(Protocol):
    """Asynchronous notification sender for triggered anomalies."""
    async def notify(self, alert: Alert) -> bool:
        ...
