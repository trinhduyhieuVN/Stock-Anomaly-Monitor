"""Tests validating abstract base classes, protocols, and FakeClock."""
import asyncio
from datetime import datetime, timezone
import pytest

from stock_monitor.live.interfaces import (
    Clock,
    TradingCalendar,
    MarketDataStreamer,
    BarAggregator,
    StateStore,
    InferenceEngine,
    AlertNotifier,
)
from stock_monitor.live.models import Alert, Bar, BarClosedEvent, MinuteStatus, QualityStatus, RawEvent, ScoreResult
from tests.live.conftest import FakeClock


def test_fake_clock_implements_protocol():
    clock = FakeClock()
    assert isinstance(clock, Clock)
    now = clock.now_utc()
    assert now.tzinfo == timezone.utc
    clock.advance(60)
    assert (clock.now_utc() - now).total_seconds() == 60


def test_fake_clock_async_sleep():
    clock = FakeClock()
    start = clock.now_utc()
    asyncio.run(clock.sleep(15.5))
    assert (clock.now_utc() - start).total_seconds() == 15.5


def test_protocol_type_checking():
    # Verify protocols can be referenced and typed without runtime import errors
    assert Clock is not None
    assert TradingCalendar is not None
    assert MarketDataStreamer is not None
    assert BarAggregator is not None
    assert StateStore is not None
    assert InferenceEngine is not None
    assert AlertNotifier is not None
