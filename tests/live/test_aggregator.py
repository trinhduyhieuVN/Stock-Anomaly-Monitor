"""Tests for EventTimeBarAggregator.

Verifies:
- CONTRACT.md compliance (items a & b).
- BarAggregator protocol compliance.
- Exact OHLCV aggregation from 5 1-minute events.
- Invariance to reordering and delay within grace window (deterministic).
- Invariance to future data perturbation (causality).
- Missing minute detection -> QualityStatus.INSUFFICIENT_DATA.
- Late arrivals after deadline emit LateArrivalEvent and do NOT mutate closed bar.
- Stale feed detection when no events arrive.
- Deduplication of identical events.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import random
from typing import List
import pytest
from hypothesis import given, strategies as st

from src.stock_monitor.live.aggregator import EventTimeBarAggregator
from src.stock_monitor.live.interfaces import BarAggregator as BarAggregatorProtocol
from src.stock_monitor.live.models import MinuteStatus, QualityStatus, RawEvent
from src.stock_monitor.live.trading_calendar import VnTradingCalendar
from tests.live.conftest import FakeClock


def create_1m_event(
    seq: int,
    symbol: str,
    dt_utc: datetime,
    o: float,
    h: float,
    l: float,
    c: float,
    v: int,
    source: str = "mock",
) -> RawEvent:
    return RawEvent(
        seq=seq,
        symbol=symbol,
        event_time_utc=dt_utc,
        recv_time_utc=dt_utc,
        source=source,
        payload={"open": o, "high": h, "low": l, "close": c, "volume": v},
    )


def test_aggregator_implements_protocol() -> None:
    cal = VnTradingCalendar()
    clock = FakeClock()
    agg = EventTimeBarAggregator(calendar=cal, clock=clock)
    assert isinstance(agg, BarAggregatorProtocol)


def test_standard_5m_aggregation_ohlcv() -> None:
    cal = VnTradingCalendar()
    # Wednesday 2026-10-14 09:15 ICT = 02:15 UTC
    t0 = datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc)
    clock = FakeClock(t0)
    agg = EventTimeBarAggregator(calendar=cal, clock=clock, grace_seconds=10.0)

    events = [
        create_1m_event(1, "FPT", t0 + timedelta(minutes=0), 100.0, 102.0, 99.0, 101.0, 1000),
        create_1m_event(2, "FPT", t0 + timedelta(minutes=1), 101.0, 103.0, 100.0, 102.0, 1500),
        create_1m_event(3, "FPT", t0 + timedelta(minutes=2), 102.0, 104.0, 101.0, 103.0, 2000),
        create_1m_event(4, "FPT", t0 + timedelta(minutes=3), 103.0, 103.5, 102.0, 102.5, 1200),
        create_1m_event(5, "FPT", t0 + timedelta(minutes=4), 102.5, 105.0, 102.0, 104.0, 3000),
    ]

    for ev in events:
        closed = agg.process_event(ev)
        assert len(closed) == 0  # Bar not closed yet

    # Event at 09:20 ICT (02:20 UTC) advances watermark >= 02:20 UTC
    t_close = t0 + timedelta(minutes=5)
    ev_watermark = create_1m_event(6, "FPT", t_close, 104.0, 104.5, 103.8, 104.2, 500)
    closed = agg.process_event(ev_watermark)

    assert len(closed) == 1
    bar_event = closed[0]
    bar = bar_event.bar

    assert bar.symbol == "FPT"
    assert bar.bar_start_utc == t0
    assert bar.bar_end_utc == t_close
    assert bar.open == 100.0
    assert bar.high == 105.0
    assert bar.low == 99.0
    assert bar.close == 104.0
    assert bar.volume == 8700
    assert bar.is_complete is True
    assert bar.quality_status == QualityStatus.OK
    assert bar.close_reason == "watermark"
    assert bar.minute_status == (MinuteStatus.PRESENT,) * 5
    assert bar_event.missing_minutes == ()


def test_reordering_within_grace_gives_identical_result() -> None:
    cal = VnTradingCalendar()
    t0 = datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc)
    t_close = t0 + timedelta(minutes=5)

    base_events = [
        create_1m_event(1, "HPG", t0 + timedelta(minutes=0), 28.0, 28.5, 27.9, 28.2, 1000),
        create_1m_event(2, "HPG", t0 + timedelta(minutes=1), 28.2, 28.4, 28.1, 28.3, 1200),
        create_1m_event(3, "HPG", t0 + timedelta(minutes=2), 28.3, 28.7, 28.2, 28.6, 1500),
        create_1m_event(4, "HPG", t0 + timedelta(minutes=3), 28.6, 28.8, 28.5, 28.7, 800),
        create_1m_event(5, "HPG", t0 + timedelta(minutes=4), 28.7, 28.9, 28.4, 28.5, 2200),
    ]

    # Run 1: Sequential
    agg1 = EventTimeBarAggregator(calendar=cal, clock=FakeClock(t0))
    for ev in base_events:
        agg1.process_event(ev)
    ev_next = create_1m_event(6, "HPG", t_close, 28.5, 28.6, 28.4, 28.5, 100)
    bar1 = agg1.process_event(ev_next)[0].bar

    # Run 2: Shuffled order
    shuffled_events = list(base_events)
    random.seed(42)
    random.shuffle(shuffled_events)

    agg2 = EventTimeBarAggregator(calendar=cal, clock=FakeClock(t0))
    for ev in shuffled_events:
        agg2.process_event(ev)
    bar2 = agg2.process_event(ev_next)[0].bar

    assert bar1.open == bar2.open
    assert bar1.high == bar2.high
    assert bar1.low == bar2.low
    assert bar1.close == bar2.close
    assert bar1.volume == bar2.volume
    assert bar1.is_complete == bar2.is_complete == True
    assert bar1.quality_status == bar2.quality_status == QualityStatus.OK


def test_missing_minute_yields_insufficient_data() -> None:
    cal = VnTradingCalendar()
    t0 = datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc)
    t_close = t0 + timedelta(minutes=5)
    clock = FakeClock(t0)
    agg = EventTimeBarAggregator(calendar=cal, clock=clock)

    # Omit minute 2 (index 2)
    events = [
        create_1m_event(1, "VCB", t0 + timedelta(minutes=0), 90.0, 91.0, 89.5, 90.5, 500),
        create_1m_event(2, "VCB", t0 + timedelta(minutes=1), 90.5, 90.8, 90.0, 90.2, 400),
        # Minute 2 missing
        create_1m_event(4, "VCB", t0 + timedelta(minutes=3), 90.2, 90.6, 90.1, 90.4, 300),
        create_1m_event(5, "VCB", t0 + timedelta(minutes=4), 90.4, 91.2, 90.3, 91.0, 600),
    ]

    for ev in events:
        agg.process_event(ev)

    ev_close = create_1m_event(6, "VCB", t_close, 91.0, 91.5, 90.8, 91.2, 200)
    closed = agg.process_event(ev_close)

    assert len(closed) == 1
    bar_event = closed[0]
    bar = bar_event.bar

    assert bar.is_complete is False
    assert bar.quality_status == QualityStatus.INSUFFICIENT_DATA
    assert bar.minute_status[2] == MinuteStatus.MISSING
    assert bar_event.missing_minutes == (2,)


def test_late_arrival_after_deadline_does_not_mutate_closed_bar() -> None:
    cal = VnTradingCalendar()
    t0 = datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc)
    t_close = t0 + timedelta(minutes=5)
    clock = FakeClock(t0)
    agg = EventTimeBarAggregator(calendar=cal, clock=clock, grace_seconds=10.0)

    # Send minutes 0, 1, 2, 3
    for i in range(4):
        agg.process_event(create_1m_event(i + 1, "SSI", t0 + timedelta(minutes=i), 30.0, 30.5, 29.8, 30.2, 100))

    # Advance clock past deadline: t_close + 10s grace
    clock.advance(5 * 60 + 15)  # 5m 15s elapsed
    closed = agg.check_deadlines()

    assert len(closed) == 1
    bar1 = closed[0].bar
    assert bar1.close_reason == "deadline"
    assert bar1.is_complete is False  # missed minute 4
    initial_volume = bar1.volume

    # Now minute 4 arrives LATE after deadline (with real current arrival timestamp)
    now_utc = clock.now_utc()
    ev_late = RawEvent(
        seq=5,
        symbol="SSI",
        event_time_utc=t0 + timedelta(minutes=4),
        recv_time_utc=now_utc,
        payload={"open": 30.2, "high": 30.8, "low": 30.0, "close": 30.6, "volume": 9999},
        source="mock",
    )
    late_closed = agg.process_event(ev_late)

    # Must NOT re-emit bar
    assert len(late_closed) == 0
    # Must record LateArrivalEvent
    assert len(agg.late_arrivals) == 1
    late_rec = agg.late_arrivals[0]
    assert late_rec.symbol == "SSI"
    assert late_rec.bar_end_utc == t_close
    assert late_rec.delay_seconds >= 0


def test_future_perturbation_invariance() -> None:
    cal = VnTradingCalendar()
    t0 = datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc)
    t_close = t0 + timedelta(minutes=5)

    base_events = [
        create_1m_event(i + 1, "ACB", t0 + timedelta(minutes=i), 25.0, 25.5, 24.8, 25.2, 100 * (i + 1))
        for i in range(5)
    ]

    # Run A with normal future event
    agg_a = EventTimeBarAggregator(calendar=cal, clock=FakeClock(t0))
    for ev in base_events:
        agg_a.process_event(ev)
    bar_a = agg_a.process_event(create_1m_event(6, "ACB", t_close, 25.2, 25.3, 25.1, 25.2, 50))[0].bar

    # Run B with drastically altered future event (price shock, huge volume)
    agg_b = EventTimeBarAggregator(calendar=cal, clock=FakeClock(t0))
    for ev in base_events:
        agg_b.process_event(ev)
    bar_b = agg_b.process_event(create_1m_event(6, "ACB", t_close, 999.0, 1000.0, 900.0, 995.0, 10000000))[0].bar

    # Closed bar for [t0, t_close) must be 100% invariant
    assert bar_a.open == bar_b.open
    assert bar_a.high == bar_b.high
    assert bar_a.low == bar_b.low
    assert bar_a.close == bar_b.close
    assert bar_a.volume == bar_b.volume
    assert bar_a.quality_status == bar_b.quality_status


def test_deduplication_is_idempotent() -> None:
    cal = VnTradingCalendar()
    t0 = datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc)
    t_close = t0 + timedelta(minutes=5)
    clock = FakeClock(t0)
    agg = EventTimeBarAggregator(calendar=cal, clock=clock)

    ev1 = create_1m_event(1, "TCB", t0, 35.0, 35.5, 34.8, 35.2, 1000)
    agg.process_event(ev1)
    # Send duplicate
    agg.process_event(ev1)

    for i in range(1, 5):
        agg.process_event(create_1m_event(i + 1, "TCB", t0 + timedelta(minutes=i), 35.2, 35.4, 35.0, 35.3, 500))

    ev_close = create_1m_event(6, "TCB", t_close, 35.3, 35.4, 35.2, 35.3, 100)
    closed = agg.process_event(ev_close)

    assert len(closed) == 1
    # Volume should be 1000 + 4 * 500 = 3000 (duplicate not double counted)
    assert closed[0].bar.volume == 3000


def test_stale_feed_detection_when_all_events_silent() -> None:
    cal = VnTradingCalendar()
    # Wednesday 2026-10-14 09:15 ICT = 02:15 UTC
    t0 = datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc)
    clock = FakeClock(t0)
    agg = EventTimeBarAggregator(calendar=cal, clock=clock, grace_seconds=10.0, symbols=["FPT"])

    # 0 events are received
    # Advance clock past first bar deadline (09:20 + 10s grace = 02:20:10 UTC)
    clock.advance(5 * 60 + 15)  # 5m 15s elapsed
    closed = agg.check_deadlines()

    assert len(closed) == 1
    bar = closed[0].bar
    assert bar.symbol == "FPT"
    assert bar.quality_status == QualityStatus.STALE_FEED
    assert bar.is_complete is False
    assert bar.close_reason == "deadline"
