"""Session phase scheduler driven by injected Clock and TradingCalendar.

Phases:
- PRE_OPEN: Before 09:15 ICT on trading days (includes ATO 09:00-09:15).
- SESSION_AM: 09:15-11:30 ICT (morning continuous matching).
- LUNCH_BREAK: 11:30-13:00 ICT.
- SESSION_PM: 13:00-14:30 ICT (afternoon continuous matching).
- POST_CLOSE: After 14:30 ICT on trading days (includes ATC and put-through).
- NON_TRADING_DAY: Weekends or declared exchange holidays.

Following CONTRACT.md:
- Scheduler only reports session phase; does NOT terminate the engine process.
- Async hooks are invoked upon phase transition.
- Tested offline with FakeClock without real time sleep.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, time
from enum import Enum
import inspect
import logging
from typing import Awaitable, Callable, List, Optional
import zoneinfo

from .interfaces import Clock, TradingCalendar

logger = logging.getLogger(__name__)

ICT_TZ = zoneinfo.ZoneInfo("Asia/Ho_Chi_Minh")


class SessionPhase(str, Enum):
    PRE_OPEN = "PRE_OPEN"
    SESSION_AM = "SESSION_AM"
    LUNCH_BREAK = "LUNCH_BREAK"
    SESSION_PM = "SESSION_PM"
    POST_CLOSE = "POST_CLOSE"
    NON_TRADING_DAY = "NON_TRADING_DAY"


PhaseChangeHook = Callable[[SessionPhase, SessionPhase], Awaitable[None]]


class SessionScheduler:
    """Monitors trading session phases and notifies subscribers on transition."""

    def __init__(self, calendar: TradingCalendar, clock: Clock) -> None:
        self.calendar = calendar
        self.clock = clock
        self._current_phase: Optional[SessionPhase] = None
        self._listeners: List[PhaseChangeHook] = []
        self._running = False

    @property
    def phase(self) -> Optional[SessionPhase]:
        """Return the most recently evaluated phase."""
        return self._current_phase

    def add_listener(self, hook: PhaseChangeHook) -> None:
        """Register an async callback (old_phase, new_phase) -> None."""
        self._listeners.append(hook)

    def current_phase(self, ts: Optional[datetime] = None) -> SessionPhase:
        """Determine phase for a given timestamp or current clock time."""
        now = ts if ts is not None else self.clock.now_utc()
        if now.tzinfo is None:
            raise ValueError(f"Timestamp must be timezone-aware: {now}")

        now_ict = now.astimezone(ICT_TZ)
        d = now_ict.date()

        if not self.calendar.is_trading_day(d):
            return SessionPhase.NON_TRADING_DAY

        t = now_ict.time()
        # Session boundaries in ICT:
        # Morning: 09:15 to 11:30
        # Lunch: 11:30 to 13:00
        # Afternoon: 13:00 to 14:30
        if t < time(9, 15):
            return SessionPhase.PRE_OPEN
        elif time(9, 15) <= t < time(11, 30):
            return SessionPhase.SESSION_AM
        elif time(11, 30) <= t < time(13, 0):
            return SessionPhase.LUNCH_BREAK
        elif time(13, 0) <= t < time(14, 30):
            return SessionPhase.SESSION_PM
        else:
            return SessionPhase.POST_CLOSE

    def phase_at(self, ts: Optional[datetime] = None) -> SessionPhase:
        """Alias for current_phase."""
        return self.current_phase(ts)

    def is_continuous_session(self, ts: Optional[datetime] = None) -> bool:
        """Return True if timestamp is within morning or afternoon continuous matching."""
        phase = self.current_phase(ts)
        return phase in {SessionPhase.SESSION_AM, SessionPhase.SESSION_PM}


    async def check_phase(self) -> SessionPhase:
        """Check current phase against clock time and trigger hooks if changed."""
        new_phase = self.current_phase()
        old_phase = self._current_phase

        if old_phase is not None and new_phase != old_phase:
            logger.info("Session phase changed: %s -> %s", old_phase.value, new_phase.value)
            self._current_phase = new_phase
            for hook in self._listeners:
                try:
                    res = hook(old_phase, new_phase)
                    if inspect.isawaitable(res):
                        await res
                except Exception as e:
                    logger.error("Error executing phase change hook: %s", e)
        else:
            self._current_phase = new_phase

        return new_phase

    async def run(self, poll_interval_seconds: float = 1.0) -> None:
        """Background loop executing check_phase periodically."""
        self._running = True
        try:
            while self._running:
                await self.check_phase()
                await self.clock.sleep(poll_interval_seconds)
        except asyncio.CancelledError:
            self._running = False
            raise

    def stop(self) -> None:
        """Signal background loop to stop."""
        self._running = False
