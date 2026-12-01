"""Trading calendar for Vietnamese stock exchanges (HOSE / HNX).

Enforces CONTRACT.md rules:
- Continuous matching sessions: Morning (09:15-11:30 ICT), Afternoon (13:00-14:30 ICT).
- 45 5-minute bars per day (27 morning + 18 afternoon).
- No bars bridge across lunch break or across days.
- Converts between UTC and Asia/Ho_Chi_Minh using dynamic ZoneInfo (no hardcoded offset).
- Loads official holidays from YAML configuration. Emits warning if current year is unlisted.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
import zoneinfo
import yaml

from .config import LiveConfig, load_config
from .interfaces import TradingCalendar as TradingCalendarProtocol

logger = logging.getLogger(__name__)

ICT_TZ = zoneinfo.ZoneInfo("Asia/Ho_Chi_Minh")
UTC_TZ = timezone.utc


class VnTradingCalendar:
    """Implementation of TradingCalendar for VN stock exchanges."""

    def __init__(
        self,
        config: Optional[LiveConfig] = None,
        holidays_file: Optional[str | Path] = None,
        current_year: Optional[int] = None,
    ) -> None:
        self.config = config or load_config()
        self.holidays: Set[date] = set()

        holidays_path = Path(holidays_file) if holidays_file else Path("configs/holidays_vn.yaml")
        self._load_holidays(holidays_path, current_year=current_year)

        # Parse session configurations from config
        self._session_configs = []
        for s in self.config.sessions:
            s_id = s.get("id", "") if isinstance(s, dict) else getattr(s, "id", "")
            s_name = s.get("name", s_id) if isinstance(s, dict) else getattr(s, "name", s_id)
            s_start = s.get("start", "") if isinstance(s, dict) else getattr(s, "start", "")
            s_end = s.get("end", "") if isinstance(s, dict) else getattr(s, "end", "")

            sh, sm = map(int, s_start.split(":"))
            eh, em = map(int, s_end.split(":"))
            self._session_configs.append({
                "id": s_id,
                "name": s_name,
                "start_time": time(sh, sm),
                "end_time": time(eh, em),
            })

    def _load_holidays(self, path: Path, current_year: Optional[int] = None) -> None:
        """Load holidays from YAML file, warning if empty for current year."""
        if path.exists():
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                raw_list = data.get("holidays") or []
                for item in raw_list:
                    if isinstance(item, str):
                        self.holidays.add(date.fromisoformat(item))
                    elif isinstance(item, date):
                        self.holidays.add(item)
            except Exception as e:
                logger.error("Failed to load holidays from %s: %s", path, e)
        else:
            logger.warning("Holidays configuration file %s not found.", path)

        year_to_check = current_year or datetime.now(ICT_TZ).year
        has_current_year_holidays = any(d.year == year_to_check for d in self.holidays)
        if not has_current_year_holidays:
            logger.warning(
                "No holidays configured for year %d in %s. Check official exchange announcements.",
                year_to_check,
                path,
            )

    def _to_date(self, dt: datetime | date | Any) -> date:
        if isinstance(dt, datetime):
            # Convert to ICT date for market day evaluation
            if dt.tzinfo is not None:
                dt_ict = dt.astimezone(ICT_TZ)
            else:
                dt_ict = dt.replace(tzinfo=UTC_TZ).astimezone(ICT_TZ)
            return dt_ict.date()
        elif isinstance(dt, date):
            return dt
        raise ValueError(f"Expected datetime or date, got {type(dt)}")

    def is_trading_day(self, dt: datetime | Any) -> bool:
        """Check if given date is a weekday and not a declared holiday."""
        d = self._to_date(dt)
        # Saturday = 5, Sunday = 6
        if d.weekday() >= 5:
            return False
        if d in self.holidays:
            return False
        return True

    def sessions(self, dt: datetime | Any) -> List[Tuple[datetime, datetime]]:
        """Return list of (start_utc, end_utc) timezone-aware datetime intervals for the day."""
        if not self.is_trading_day(dt):
            return []

        d = self._to_date(dt)
        result: List[Tuple[datetime, datetime]] = []
        for s in self._session_configs:
            start_ict = datetime.combine(d, s["start_time"], tzinfo=ICT_TZ)
            end_ict = datetime.combine(d, s["end_time"], tzinfo=ICT_TZ)
            start_utc = start_ict.astimezone(UTC_TZ)
            end_utc = end_ict.astimezone(UTC_TZ)
            result.append((start_utc, end_utc))
        return result

    def bar_boundaries(self, dt: datetime | Any) -> List[datetime]:
        """Return sorted list of bar_end UTC timestamps for all 5m bars in the trading day.

        Default: 27 bars (morning) + 18 bars (afternoon) = 45 bars.
        Bars are strictly aligned to 5 minutes: [start, start + 5m, ..., end].
        """
        if not self.is_trading_day(dt):
            return []

        bar_ends_utc: List[datetime] = []
        bar_delta = timedelta(minutes=5)

        for start_utc, end_utc in self.sessions(dt):
            current_bar_end = start_utc + bar_delta
            while current_bar_end <= end_utc:
                bar_ends_utc.append(current_bar_end)
                current_bar_end += bar_delta

        return sorted(bar_ends_utc)

    def session_of(self, ts: datetime) -> Optional[str]:
        """Return session id ('morning', 'afternoon') if ts is within a continuous matching session."""
        if ts.tzinfo is None:
            raise ValueError(f"Timestamp must be timezone-aware: {ts}")

        ts_ict = ts.astimezone(ICT_TZ)
        d = ts_ict.date()
        if not self.is_trading_day(d):
            return None

        t = ts_ict.time()
        for s in self._session_configs:
            if s["start_time"] <= t < s["end_time"]:
                return s["id"]
        return None

    def next_bar_end(self, ts: datetime) -> Optional[datetime]:
        """Return the bar_end of the bar containing ts, or the first bar_end of the next session.

        Rules:
        - If ts is in a 5m bar [bar_start, bar_end), returns bar_end.
        - If ts is before morning session on trading day, returns first bar_end of morning.
        - If ts is in lunch break on trading day, returns first bar_end of afternoon.
        - If ts is after afternoon close, weekend, or holiday, searches forward to the first bar_end of the next trading day.
        """
        if ts.tzinfo is None:
            raise ValueError(f"Timestamp must be timezone-aware: {ts}")

        ts_utc = ts.astimezone(UTC_TZ)
        ts_ict = ts.astimezone(ICT_TZ)
        current_date = ts_ict.date()

        # Check up to 30 days ahead to find next bar
        for day_offset in range(30):
            check_date = current_date + timedelta(days=day_offset)
            if not self.is_trading_day(check_date):
                continue

            boundaries = self.bar_boundaries(check_date)
            for bar_end in boundaries:
                # A bar with boundary bar_end covers (bar_end - 5m, bar_end]
                bar_start = bar_end - timedelta(minutes=5)
                # If ts falls within [bar_start, bar_end), this is the active bar
                if bar_start <= ts_utc < bar_end:
                    return bar_end
                # If ts is before bar_start and we haven't passed bar_end yet
                if ts_utc < bar_start:
                    return bar_end

        return None
