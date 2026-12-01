"""Event-time 5-minute bar aggregator with watermark, grace window, and quality tagging.

Following CONTRACT.md (items a & b) and Architecture v2:
- Aggregates raw 1m/tick events into 5m [start, end) bars aligned with TradingCalendar.
- Bar closed by Watermark (event_time >= bar_end) or Deadline timeout (bar_end + grace_seconds).
- Wall clock is NEVER used to assign events to bars.
- Classifies each minute into: present, no_trade_confirmed, or missing.
- Gaps / missing minutes mark quality_status = insufficient_data without interpolating.
- Silent feed across all symbols marks quality_status = stale_feed.
- Late arrivals after closure emit LateArrivalEvent without modifying or re-emitting closed bars.
- Deduplicates events by (symbol, minute_start, source, seq). Idempotent.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
from typing import Callable, Dict, List, Optional, Set, Tuple

from .interfaces import BarAggregator as BarAggregatorProtocol, Clock, TradingCalendar
from .models import Bar, BarClosedEvent, LateArrivalEvent, MinuteStatus, QualityStatus, RawEvent

logger = logging.getLogger(__name__)


@dataclass
class _MinuteBucket:
    """1-minute data within a 5-minute bar."""
    minute_index: int  # 0 to 4
    minute_start_utc: datetime
    open: float = 0.0
    high: float = 0.0
    low: float = 0.0
    close: float = 0.0
    volume: int = 0
    status: MinuteStatus = MinuteStatus.MISSING
    has_trades: bool = False

    def update(self, open_p: float, high_p: float, low_p: float, close_p: float, vol: int) -> None:
        if not self.has_trades:
            self.open = open_p
            self.high = high_p
            self.low = low_p
            self.close = close_p
            self.volume = vol
            self.has_trades = True
        else:
            self.high = max(self.high, high_p)
            self.low = min(self.low, low_p)
            self.close = close_p
            self.volume += vol
        self.status = MinuteStatus.PRESENT


@dataclass
class _BarAccumulator:
    """In-flight 5-minute bar accumulator for a single symbol."""
    symbol: str
    bar_start_utc: datetime
    bar_end_utc: datetime
    session_id: str
    minutes: Dict[int, _MinuteBucket] = field(default_factory=dict)
    first_recv_ts_utc: Optional[datetime] = None
    last_recv_ts_utc: Optional[datetime] = None

    def __post_init__(self) -> None:
        if not self.minutes:
            for i in range(5):
                m_start = self.bar_start_utc + timedelta(minutes=i)
                self.minutes[i] = _MinuteBucket(minute_index=i, minute_start_utc=m_start)


class EventTimeBarAggregator:
    """Aggregates raw market events into causal 5m bars based on event-time."""

    def __init__(
        self,
        calendar: TradingCalendar,
        clock: Clock,
        grace_seconds: float = 10.0,
        symbols: Optional[List[str]] = None,
        on_late_arrival: Optional[Callable[[LateArrivalEvent], None]] = None,
    ) -> None:
        self.calendar = calendar
        self.clock = clock
        self.grace_seconds = grace_seconds
        self.symbols = set(symbols or [])
        self.on_late_arrival = on_late_arrival

        self._watermark: Optional[datetime] = None
        self._last_event_recv_time: Optional[datetime] = None
        self._feed_event_count: int = 0

        # In-flight active bars: (symbol, bar_end_utc) -> _BarAccumulator
        self._active_bars: Dict[Tuple[str, datetime], _BarAccumulator] = {}
        # Closed bars tracking to prevent duplicates and detect late arrivals
        self._closed_bars: Dict[Tuple[str, datetime], datetime] = {}  # key -> closed_at_utc
        # Deduplication tracking: (symbol, minute_start_utc, source, seq)
        self._seen_events: Set[Tuple[str, datetime, str, int]] = set()
        # Track late arrival events
        self.late_arrivals: List[LateArrivalEvent] = []

    @property
    def watermark(self) -> Optional[datetime]:
        return self._watermark

    def _get_minute_start(self, dt_utc: datetime) -> datetime:
        return dt_utc.replace(second=0, microsecond=0)

    def _extract_ohlcv(self, payload: Dict[str, Any]) -> Tuple[float, float, float, float, int]:
        """Extract OHLCV from payload, handling both 1m bar and tick format."""
        if "open" in payload and "close" in payload:
            o = float(payload.get("open", 0.0))
            h = float(payload.get("high", o))
            l = float(payload.get("low", o))
            c = float(payload.get("close", o))
            v = int(payload.get("volume", 0))
            return o, h, l, c, v
        elif "price" in payload:
            p = float(payload["price"])
            v = int(payload.get("volume", 0))
            return p, p, p, p, v
        return 0.0, 0.0, 0.0, 0.0, 0

    def process_event(self, event: RawEvent) -> List[BarClosedEvent]:
        """Process an incoming RawEvent and return any newly closed 5m bars."""
        if self.symbols and event.symbol not in self.symbols:
            return []

        # Update global arrival tracking
        self._last_event_recv_time = event.recv_time_utc
        self._feed_event_count += 1

        # Check if event is within continuous matching hours
        session_id = self.calendar.session_of(event.event_time_utc)
        if session_id is None:
            # Events in ATO, ATC, lunch, or outside hours do not form continuous 5m bars
            return []

        bar_end = self.calendar.next_bar_end(event.event_time_utc)
        if bar_end is None:
            return []

        bar_start = bar_end - timedelta(minutes=5)
        # Ensure event actually belongs to [bar_start, bar_end)
        if not (bar_start <= event.event_time_utc < bar_end):
            return []

        minute_start = self._get_minute_start(event.event_time_utc)
        minute_idx = int((minute_start - bar_start).total_seconds() // 60)
        if minute_idx < 0 or minute_idx > 4:
            return []

        key = (event.symbol, bar_end)

        # 1. Check if bar has already been closed -> Late Arrival
        if key in self._closed_bars:
            closed_at = self._closed_bars[key]
            now_utc = self.clock.now_utc()
            recv_ts = event.recv_time_utc if event.recv_time_utc >= closed_at else now_utc
            delay_sec = max(0.0, (recv_ts - closed_at).total_seconds())
            late_ev = LateArrivalEvent(
                symbol=event.symbol,
                event=event,
                bar_end_utc=bar_end,
                closed_at_utc=closed_at,
                arrived_at_utc=recv_ts,
                delay_seconds=delay_sec,
            )
            self.late_arrivals.append(late_ev)
            logger.warning(
                "LateArrivalEvent for %s bar_end=%s delay=%.2fs (closed at %s)",
                event.symbol,
                bar_end.isoformat(),
                delay_sec,
                closed_at.isoformat(),
            )
            if self.on_late_arrival:
                self.on_late_arrival(late_ev)
            return []

        # 2. Deduplication check
        dedup_key = (event.symbol, minute_start, event.source, event.seq)
        if dedup_key in self._seen_events:
            logger.debug("Duplicate event dropped: %s", dedup_key)
            return []
        self._seen_events.add(dedup_key)

        # 3. Retrieve or create accumulator
        if key not in self._active_bars:
            self._active_bars[key] = _BarAccumulator(
                symbol=event.symbol,
                bar_start_utc=bar_start,
                bar_end_utc=bar_end,
                session_id=session_id,
                first_recv_ts_utc=event.recv_time_utc,
            )

        accum = self._active_bars[key]
        accum.last_recv_ts_utc = event.recv_time_utc

        # Check explicit no-trade flag
        is_no_trade = event.payload.get("no_trade", False) or event.payload.get("is_no_trade", False)
        if is_no_trade:
            accum.minutes[minute_idx].status = MinuteStatus.NO_TRADE_CONFIRMED
        else:
            o, h, l, c, v = self._extract_ohlcv(event.payload)
            accum.minutes[minute_idx].update(o, h, l, c, v)

        # 4. Advance watermark if event_time is higher
        closed_events: List[BarClosedEvent] = []
        if self._watermark is None or event.event_time_utc > self._watermark:
            self._watermark = event.event_time_utc
            closed_events.extend(self._close_bars_by_watermark(event.recv_time_utc))

        # 5. Check deadline timeouts
        closed_events.extend(self.check_deadlines())

        return closed_events

    def advance_watermark(self, watermark: datetime) -> List[BarClosedEvent]:
        """Explicitly advance feed watermark and close any ready bars."""
        if watermark.tzinfo is None:
            raise ValueError(f"Watermark must be timezone-aware UTC: {watermark}")
        watermark_utc = watermark.astimezone(timezone.utc)
        if self._watermark is None or watermark_utc > self._watermark:
            self._watermark = watermark_utc
            recv_ts = self.clock.now_utc()
            return self._close_bars_by_watermark(recv_ts)
        return []

    def check_deadlines(self) -> List[BarClosedEvent]:
        """Check if any active or expected bars have exceeded bar_end + grace_seconds."""
        now_utc = self.clock.now_utc()
        grace_delta = timedelta(seconds=self.grace_seconds)
        closed_events: List[BarClosedEvent] = []

        # 1. Close active in-flight accumulators past deadline
        keys_to_close = [
            key for key, accum in self._active_bars.items()
            if now_utc >= accum.bar_end_utc + grace_delta
        ]

        for key in keys_to_close:
            accum = self._active_bars.pop(key)
            closed_events.append(self._finalize_bar(accum, close_reason="deadline", recv_ts=now_utc))

        # 2. Detect unpopulated expected bars for configured symbols (stale feed / total drop)
        if self.symbols:
            day_boundaries = self.calendar.bar_boundaries(now_utc)
            for b_end in day_boundaries:
                if b_end + grace_delta <= now_utc:
                    b_start = b_end - timedelta(minutes=5)
                    b_session = self.calendar.session_of(b_start)
                    if b_session is not None:
                        for sym in sorted(self.symbols):
                            key = (sym, b_end)
                            if key not in self._closed_bars and key not in self._active_bars:
                                empty_accum = _BarAccumulator(
                                    symbol=sym,
                                    bar_start_utc=b_start,
                                    bar_end_utc=b_end,
                                    session_id=b_session,
                                )
                                closed_events.append(
                                    self._finalize_bar(empty_accum, close_reason="deadline", recv_ts=now_utc)
                                )

        return closed_events

    def _close_bars_by_watermark(self, recv_ts: datetime) -> List[BarClosedEvent]:
        """Close any bars whose bar_end <= watermark."""
        if self._watermark is None:
            return []

        closed_events: List[BarClosedEvent] = []
        keys_to_close = [
            key for key, accum in self._active_bars.items()
            if accum.bar_end_utc <= self._watermark
        ]

        for key in keys_to_close:
            accum = self._active_bars.pop(key)
            closed_events.append(self._finalize_bar(accum, close_reason="watermark", recv_ts=recv_ts))

        return closed_events

    def _finalize_bar(self, accum: _BarAccumulator, close_reason: str, recv_ts: datetime) -> BarClosedEvent:
        """Construct Bar and BarClosedEvent from accumulator."""
        minute_statuses: List[MinuteStatus] = []
        missing_indices: List[int] = []
        valid_minutes: List[_MinuteBucket] = []

        for i in range(5):
            m = accum.minutes[i]
            minute_statuses.append(m.status)
            if m.status == MinuteStatus.MISSING:
                missing_indices.append(i)
            elif m.status == MinuteStatus.PRESENT and m.has_trades:
                valid_minutes.append(m)

        # Check silent feed condition
        is_stale_feed = (self._feed_event_count == 0)

        if is_stale_feed:
            quality = QualityStatus.STALE_FEED
            is_complete = False
            o, h, l, c, v = 0.0, 0.0, 0.0, 0.0, 0
        elif missing_indices:
            quality = QualityStatus.INSUFFICIENT_DATA
            is_complete = False
            if valid_minutes:
                o = valid_minutes[0].open
                h = max(m.high for m in valid_minutes)
                l = min(m.low for m in valid_minutes)
                c = valid_minutes[-1].close
                v = sum(m.volume for m in valid_minutes)
            else:
                o, h, l, c, v = 0.0, 0.0, 0.0, 0.0, 0
        else:
            # All 5 minutes are present or confirmed no-trade
            is_complete = True
            quality = QualityStatus.OK
            if valid_minutes:
                o = valid_minutes[0].open
                h = max(m.high for m in valid_minutes)
                l = min(m.low for m in valid_minutes)
                c = valid_minutes[-1].close
                v = sum(m.volume for m in valid_minutes)
            else:
                # All minutes were confirmed no-trade
                o, h, l, c, v = 1.0, 1.0, 1.0, 1.0, 0  # placeholder positive prices

        bar = Bar(
            symbol=accum.symbol,
            bar_start_utc=accum.bar_start_utc,
            bar_end_utc=accum.bar_end_utc,
            open=o,
            high=h,
            low=l,
            close=c,
            volume=v,
            is_complete=is_complete,
            minute_status=tuple(minute_statuses),
            quality_status=quality,
            close_reason=close_reason,
            session_id=accum.session_id,
            period=accum.session_id,
        )

        now_utc = self.clock.now_utc()
        watermark_to_record = self._watermark or accum.bar_end_utc

        event = BarClosedEvent(
            bar=bar,
            emitted_at_utc=now_utc,
            watermark_utc=watermark_to_record,
            recv_ts_closing_event=recv_ts,
            missing_minutes=tuple(missing_indices),
        )

        # Mark as closed
        self._closed_bars[(accum.symbol, accum.bar_end_utc)] = now_utc

        return event

    def flush(self) -> List[BarClosedEvent]:
        """Flush and close all remaining active bars."""
        now_utc = self.clock.now_utc()
        closed_events: List[BarClosedEvent] = []
        keys = list(self._active_bars.keys())
        for key in keys:
            accum = self._active_bars.pop(key)
            closed_events.append(self._finalize_bar(accum, close_reason="deadline", recv_ts=now_utc))
        return closed_events

    push_event = process_event
