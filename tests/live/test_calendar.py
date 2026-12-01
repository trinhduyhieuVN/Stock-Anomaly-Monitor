"""Tests for TradingCalendar and SessionScheduler.

Verifies:
- CONTRACT.md conformance: 45 5-minute bars per day (27 AM + 18 PM).
- No bars bridge across lunch break or across days.
- Monotonicity and alignment of bar_end.
- Weekends and holiday handling.
- Timezone conversions (UTC <-> Asia/Ho_Chi_Minh).
- SessionScheduler state machine driven by FakeClock.
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import tempfile
import pytest
from hypothesis import given, strategies as st
import zoneinfo
import yaml

from src.stock_monitor.live.config import LiveConfig
from src.stock_monitor.live.interfaces import TradingCalendar as TradingCalendarProtocol
from src.stock_monitor.live.scheduler import SessionPhase, SessionScheduler
from src.stock_monitor.live.trading_calendar import ICT_TZ, UTC_TZ, VnTradingCalendar
from tests.live.conftest import FakeClock


def test_trading_calendar_implements_protocol() -> None:
    cal = VnTradingCalendar()
    assert isinstance(cal, TradingCalendarProtocol)


def test_standard_trading_day_bar_count_and_boundaries() -> None:
    # Wednesday 2026-10-14 is a regular trading day
    cal = VnTradingCalendar()
    trading_date = date(2026, 10, 14)
    assert cal.is_trading_day(trading_date) is True

    sessions = cal.sessions(trading_date)
    assert len(sessions) == 2

    # Morning session in ICT: 09:15 -> 11:30 (UTC: 02:15 -> 04:30)
    am_start, am_end = sessions[0]
    assert am_start.astimezone(ICT_TZ).time() == time(9, 15)
    assert am_end.astimezone(ICT_TZ).time() == time(11, 30)
    assert am_start.tzinfo == timezone.utc
    assert am_end.tzinfo == timezone.utc

    # Afternoon session in ICT: 13:00 -> 14:30 (UTC: 06:00 -> 07:30)
    pm_start, pm_end = sessions[1]
    assert pm_start.astimezone(ICT_TZ).time() == time(13, 0)
    assert pm_end.astimezone(ICT_TZ).time() == time(14, 30)

    bars = cal.bar_boundaries(trading_date)
    # CONTRACT: exactly 45 bars (27 AM + 18 PM)
    assert len(bars) == 45

    # Morning bars: 27 bars ending 09:20, 09:25, ..., 11:30
    am_bars = [b for b in bars if b <= am_end]
    pm_bars = [b for b in bars if b > am_end]
    assert len(am_bars) == 27
    assert len(pm_bars) == 18

    # First and last morning bars
    assert am_bars[0].astimezone(ICT_TZ).time() == time(9, 20)
    assert am_bars[-1].astimezone(ICT_TZ).time() == time(11, 30)

    # First and last afternoon bars
    assert pm_bars[0].astimezone(ICT_TZ).time() == time(13, 5)
    assert pm_bars[-1].astimezone(ICT_TZ).time() == time(14, 30)

    # Check strict monotonicity and 5m spacing
    for i in range(len(bars) - 1):
        assert bars[i + 1] > bars[i]

    # Check alignment
    for b in bars:
        b_ict = b.astimezone(ICT_TZ)
        assert b_ict.minute % 5 == 0
        assert b_ict.second == 0
        assert b_ict.microsecond == 0


def test_weekend_handling() -> None:
    cal = VnTradingCalendar()
    saturday = date(2026, 10, 17)
    sunday = date(2026, 10, 18)

    assert cal.is_trading_day(saturday) is False
    assert cal.is_trading_day(sunday) is False
    assert cal.sessions(saturday) == []
    assert cal.bar_boundaries(sunday) == []


def test_holiday_loading_and_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    holiday_file = tmp_path / "test_holidays.yaml"
    holiday_data = {
        "holidays": ["2026-09-02", "2026-04-30"]
    }
    with open(holiday_file, "w", encoding="utf-8") as f:
        yaml.safe_dump(holiday_data, f)

    cal = VnTradingCalendar(holidays_file=holiday_file, current_year=2026)
    assert cal.is_trading_day(date(2026, 9, 2)) is False
    assert cal.is_trading_day(date(2026, 4, 30)) is False
    # Next day is trading day
    assert cal.is_trading_day(date(2026, 9, 3)) is True

    # Test warning when no holidays for target year
    with caplog.at_level("WARNING"):
        _ = VnTradingCalendar(holidays_file=holiday_file, current_year=2027)
    assert "No holidays configured for year 2027" in caplog.text


def test_session_of() -> None:
    cal = VnTradingCalendar()
    # Wednesday 2026-10-14
    # 09:05 ICT (ATO) -> None
    t_ato = datetime(2026, 10, 14, 9, 5, tzinfo=ICT_TZ)
    assert cal.session_of(t_ato) is None

    # 09:15 ICT -> morning
    t_am_start = datetime(2026, 10, 14, 9, 15, tzinfo=ICT_TZ)
    assert cal.session_of(t_am_start) == "morning"

    # 10:30 ICT -> morning
    t_am_mid = datetime(2026, 10, 14, 10, 30, tzinfo=ICT_TZ)
    assert cal.session_of(t_am_mid) == "morning"

    # 11:30 ICT -> None (lunch starts at 11:30)
    t_lunch = datetime(2026, 10, 14, 11, 30, tzinfo=ICT_TZ)
    assert cal.session_of(t_lunch) is None

    # 13:00 ICT -> afternoon
    t_pm_start = datetime(2026, 10, 14, 13, 0, tzinfo=ICT_TZ)
    assert cal.session_of(t_pm_start) == "afternoon"

    # 14:30 ICT -> None (ATC starts at 14:30)
    t_atc = datetime(2026, 10, 14, 14, 30, tzinfo=ICT_TZ)
    assert cal.session_of(t_atc) is None


def test_next_bar_end_progression() -> None:
    cal = VnTradingCalendar()

    # 09:10 ICT (before morning session) -> first bar ends 09:20 ICT
    t = datetime(2026, 10, 14, 9, 10, tzinfo=ICT_TZ)
    nxt = cal.next_bar_end(t)
    assert nxt is not None
    assert nxt.astimezone(ICT_TZ).time() == time(9, 20)

    # 09:17 ICT (inside 09:15-09:20 bar) -> ends 09:20 ICT
    t = datetime(2026, 10, 14, 9, 17, tzinfo=ICT_TZ)
    nxt = cal.next_bar_end(t)
    assert nxt is not None
    assert nxt.astimezone(ICT_TZ).time() == time(9, 20)

    # 09:20 ICT (exact boundary) -> next bar ends 09:25 ICT
    t = datetime(2026, 10, 14, 9, 20, tzinfo=ICT_TZ)
    nxt = cal.next_bar_end(t)
    assert nxt is not None
    assert nxt.astimezone(ICT_TZ).time() == time(9, 25)

    # 12:00 ICT (during lunch break) -> next bar ends 13:05 ICT
    t = datetime(2026, 10, 14, 12, 0, tzinfo=ICT_TZ)
    nxt = cal.next_bar_end(t)
    assert nxt is not None
    assert nxt.astimezone(ICT_TZ).time() == time(13, 5)

    # 15:00 ICT on Wednesday 2026-10-14 (post close) -> next bar is 09:20 on Thursday 2026-10-15
    t = datetime(2026, 10, 14, 15, 0, tzinfo=ICT_TZ)
    nxt = cal.next_bar_end(t)
    assert nxt is not None
    assert nxt.astimezone(ICT_TZ).date() == date(2026, 10, 15)
    assert nxt.astimezone(ICT_TZ).time() == time(9, 20)

    # 16:00 ICT on Friday 2026-10-16 -> next bar is 09:20 on Monday 2026-10-19
    t_fri = datetime(2026, 10, 16, 16, 0, tzinfo=ICT_TZ)
    nxt = cal.next_bar_end(t_fri)
    assert nxt is not None
    assert nxt.astimezone(ICT_TZ).date() == date(2026, 10, 19)
    assert nxt.astimezone(ICT_TZ).time() == time(9, 20)


@given(st.dates(min_value=date(2026, 1, 1), max_value=date(2026, 12, 31)))
def test_hypothesis_bar_properties_across_year(d: date) -> None:
    cal = VnTradingCalendar()
    is_trading = cal.is_trading_day(d)

    if not is_trading:
        assert cal.sessions(d) == []
        assert cal.bar_boundaries(d) == []
    else:
        bars = cal.bar_boundaries(d)
        assert len(bars) == 45
        # Strictly monotonic
        for i in range(len(bars) - 1):
            assert bars[i + 1] > bars[i]
        # All 5-minute aligned in ICT
        for b in bars:
            b_ict = b.astimezone(ICT_TZ)
            assert b_ict.minute % 5 == 0
            assert b_ict.second == 0


@pytest.mark.asyncio
async def test_session_scheduler_transitions_with_fake_clock() -> None:
    # Set FakeClock to Wednesday 2026-10-14 08:30:00 ICT (01:30:00 UTC)
    start_utc = datetime(2026, 10, 14, 1, 30, 0, tzinfo=timezone.utc)
    clock = FakeClock(start_utc=start_utc)
    cal = VnTradingCalendar()
    scheduler = SessionScheduler(calendar=cal, clock=clock)

    history = []

    async def on_transition(old_p: SessionPhase, new_p: SessionPhase) -> None:
        history.append((old_p, new_p))

    scheduler.add_listener(on_transition)

    # Step 1: Pre-open at 08:30 ICT
    phase = await scheduler.check_phase()
    assert phase == SessionPhase.PRE_OPEN
    assert scheduler.phase == SessionPhase.PRE_OPEN
    assert len(history) == 0  # Initial check does not fire old->new

    # Step 2: Advance to 09:14:59 ICT (still PRE_OPEN)
    # 08:30 to 09:14:59 = 44m 59s = 2699s
    clock.advance(2699)
    phase = await scheduler.check_phase()
    assert phase == SessionPhase.PRE_OPEN
    assert len(history) == 0

    # Step 3: Advance 2 seconds to 09:15:01 ICT -> transitions to SESSION_AM
    clock.advance(2)
    phase = await scheduler.check_phase()
    assert phase == SessionPhase.SESSION_AM
    assert len(history) == 1
    assert history[-1] == (SessionPhase.PRE_OPEN, SessionPhase.SESSION_AM)

    # Step 4: Advance to 11:30:00 ICT -> transitions to LUNCH_BREAK
    # 09:15:01 to 11:30:00 = 2h 14m 59s = 8099s
    clock.advance(8099)
    phase = await scheduler.check_phase()
    assert phase == SessionPhase.LUNCH_BREAK
    assert len(history) == 2
    assert history[-1] == (SessionPhase.SESSION_AM, SessionPhase.LUNCH_BREAK)

    # Step 5: Advance to 13:00:00 ICT -> transitions to SESSION_PM
    # 11:30 to 13:00 = 1h 30m = 5400s
    clock.advance(5400)
    phase = await scheduler.check_phase()
    assert phase == SessionPhase.SESSION_PM
    assert len(history) == 3
    assert history[-1] == (SessionPhase.LUNCH_BREAK, SessionPhase.SESSION_PM)

    # Step 6: Advance to 14:30:00 ICT -> transitions to POST_CLOSE
    # 13:00 to 14:30 = 1h 30m = 5400s
    clock.advance(5400)
    phase = await scheduler.check_phase()
    assert phase == SessionPhase.POST_CLOSE
    assert len(history) == 4
    assert history[-1] == (SessionPhase.SESSION_PM, SessionPhase.POST_CLOSE)

    # Step 7: Advance to Saturday 2026-10-17 10:00 ICT -> NON_TRADING_DAY
    # Post close 14:30 Wed to Sat 10:00 = 2 days 19.5 hours = 243000s
    clock.advance(243000)
    phase = await scheduler.check_phase()
    assert phase == SessionPhase.NON_TRADING_DAY
    assert len(history) == 5
    assert history[-1] == (SessionPhase.POST_CLOSE, SessionPhase.NON_TRADING_DAY)
