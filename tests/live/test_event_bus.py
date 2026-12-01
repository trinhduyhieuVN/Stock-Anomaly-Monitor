"""Tests for EventBus: publish, subscribe, error isolation, and backpressure."""
from __future__ import annotations

import asyncio
from typing import List
import pytest

from src.stock_monitor.live.event_bus import EventBus


@pytest.mark.asyncio
async def test_event_bus_publish_and_subscribe() -> None:
    bus = EventBus(maxsize=100)
    received: List[str] = []

    async def subscriber(event: str) -> None:
        received.append(event)

    bus.subscribe(subscriber)
    await bus.start()

    for i in range(5):
        await bus.publish(f"msg_{i}")

    await bus.join()
    await bus.stop()

    assert len(received) == 5
    assert received == [f"msg_{i}" for i in range(5)]
    assert bus.events_published == 5
    assert bus.events_delivered == 5


@pytest.mark.asyncio
async def test_event_bus_error_isolation() -> None:
    bus = EventBus(maxsize=100)
    good_results: List[str] = []

    async def faulty_subscriber(event: str) -> None:
        if event == "bad_msg":
            raise RuntimeError("Subscriber explosion!")

    async def healthy_subscriber(event: str) -> None:
        good_results.append(event)

    bus.subscribe(faulty_subscriber)
    bus.subscribe(healthy_subscriber)
    await bus.start()

    await bus.publish("good_1")
    await bus.publish("bad_msg")
    await bus.publish("good_2")

    await bus.join()
    await bus.stop()

    # Faulty subscriber error did NOT stop healthy subscriber from receiving all messages
    assert good_results == ["good_1", "bad_msg", "good_2"]


@pytest.mark.asyncio
async def test_event_bus_backpressure_does_not_drop_events() -> None:
    # Very small queue
    bus = EventBus(maxsize=3)
    received: List[int] = []

    async def slow_subscriber(event: int) -> None:
        await asyncio.sleep(0.01)
        received.append(event)

    bus.subscribe(slow_subscriber)
    await bus.start()

    # Publish 10 items rapidly
    for i in range(10):
        await bus.publish(i)

    await bus.join()
    await bus.stop()

    # Verify backpressure was recorded and NO events were dropped
    assert bus.backpressure_count > 0
    assert len(received) == 10
    assert received == list(range(10))
