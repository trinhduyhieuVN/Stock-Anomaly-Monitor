"""Bounded asynchronous event bus with explicit backpressure and error isolation.

Following CONTRACT.md & Architecture v2:
- asyncio.Queue with configurable bounded size (default: 1000).
- Backpressure policy: Blocks on publication when queue is full; never silently drops BarClosedEvent.
- Measures and reports backpressure events for observability.
- Fault isolation: An exception in one subscriber does NOT crash the event bus or disrupt other subscribers.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Awaitable, Callable, List, Optional

logger = logging.getLogger(__name__)

EventHandler = Callable[[Any], Awaitable[None]]


class EventBus:
    """Bounded, async in-process pub/sub event bus."""

    def __init__(self, maxsize: int = 1000) -> None:
        self.maxsize = maxsize
        self._queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=maxsize)
        self._subscribers: List[EventHandler] = []
        self._running: bool = False
        self._worker_task: Optional[asyncio.Task[None]] = None
        self.backpressure_count: int = 0
        self.events_published: int = 0
        self.events_delivered: int = 0

    def subscribe(self, handler: EventHandler) -> None:
        """Register an async subscriber callback."""
        self._subscribers.append(handler)

    def unsubscribe(self, handler: EventHandler) -> None:
        """Unregister an async subscriber callback."""
        if handler in self._subscribers:
            self._subscribers.remove(handler)


    async def publish(self, event: Any) -> None:
        """Publish an event onto the bounded queue.

        Backpressure rule: If queue is full, increments backpressure_count and awaits space.
        Does NOT silently drop events.
        """
        if self._queue.full():
            self.backpressure_count += 1
            logger.warning("EventBus queue full (depth=%d). Applying backpressure.", self._queue.qsize())

        await self._queue.put(event)
        self.events_published += 1

    async def start(self) -> None:
        """Start the background consumer dispatch loop."""
        if self._running:
            return
        self._running = True
        self._worker_task = asyncio.create_task(self._dispatcher_loop())

    async def _dispatcher_loop(self) -> None:
        while self._running:
            try:
                event = await self._queue.get()
                for handler in self._subscribers:
                    try:
                        res = handler(event)
                        if inspect.isawaitable(res):
                            await res
                    except Exception as e:
                        logger.error("Error in EventBus subscriber %s: %s", handler, e, exc_info=True)
                self.events_delivered += 1
                self._queue.task_done()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Unexpected error in EventBus dispatcher loop: %s", exc)

    async def stop(self) -> None:
        """Gracefully stop event bus and cancel background dispatcher."""
        self._running = False
        if self._worker_task is not None:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
            self._worker_task = None

    async def join(self) -> None:
        """Wait until all queued events are completely delivered."""
        await self._queue.join()

    @property
    def qsize(self) -> int:
        return self._queue.qsize()
