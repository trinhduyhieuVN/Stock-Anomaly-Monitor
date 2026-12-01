"""Multi-symbol state store managing context windows, warm-up, and tape recovery.

Following CONTRACT.md (item d):
- Sliding context window of 12 bars (FPT, HPG, VCB) or 6 bars (VNM, ACB, TCB, MBB, SSI).
- Target bar T is scored against the past N bars (not included in history).
- Default context_policy: "intraday_reset" (reset across lunch break and across days).
- Any gap or bar with quality_status != OK invalidates context, requiring N clean consecutive bars.
- Corporate actions (ex-dividend, split, halt) read from configs/corporate_actions.yaml.
- Rebuild state deterministically from raw market data tape (tape is single source of truth).
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
import logging
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional, Set, Tuple
import yaml

from .config import LiveConfig, load_live_config
from .interfaces import StateStore as StateStoreProtocol
from .models import Bar, MinuteStatus, QualityStatus
from .tape import TapeReader, TapeRecord

logger = logging.getLogger(__name__)

# Default window lengths per CONTRACT.md item d
DEFAULT_WINDOW_LENGTHS = {
    "FPT": 12,
    "HPG": 12,
    "VCB": 12,
    "VNM": 6,
    "ACB": 6,
    "TCB": 6,
    "MBB": 6,
    "SSI": 6,
}


@dataclass
class CorporateAction:
    symbol: str
    action_date: date
    event_type: str
    description: str = ""


class MemoryStateStore:
    """In-memory sliding window manager satisfying StateStore protocol."""

    def __init__(
        self,
        config: Optional[LiveConfig] = None,
        corporate_actions_file: Optional[str | Path] = None,
        custom_window_lengths: Optional[Dict[str, int]] = None,
    ) -> None:
        self.config = config or load_live_config()
        self.context_policy = self.config.context_policy  # "intraday_reset" | "carry_over_lunch" | "carry_over_day"

        self._window_lengths = dict(DEFAULT_WINDOW_LENGTHS)
        if custom_window_lengths:
            self._window_lengths.update(custom_window_lengths)

        # symbol -> deque of clean Bar objects
        self._buffers: Dict[str, Deque[Bar]] = {}
        # symbol -> last seen bar's session_id
        self._last_sessions: Dict[str, str] = {}
        # symbol -> last seen bar's date
        self._last_dates: Dict[str, date] = {}
        # symbol -> consecutive clean bars counter
        self._clean_streak: Dict[str, int] = {}
        # Corporate actions cache: (symbol, date) -> CorporateAction
        self.corporate_actions: Dict[Tuple[str, date], CorporateAction] = {}
        self._load_corporate_actions(corporate_actions_file or Path("configs/corporate_actions.yaml"))

    def _load_corporate_actions(self, path: Path | str) -> None:
        p = Path(path)
        if not p.exists():
            return
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            actions = data.get("corporate_actions") or []
            for item in actions:
                if isinstance(item, dict):
                    sym = item.get("symbol", "").upper()
                    dt_str = item.get("date")
                    if sym and dt_str:
                        d = date.fromisoformat(str(dt_str))
                        self.corporate_actions[(sym, d)] = CorporateAction(
                            symbol=sym,
                            action_date=d,
                            event_type=item.get("event_type", "ex_dividend"),
                            description=item.get("description", ""),
                        )
        except Exception as e:
            logger.error("Failed to load corporate actions from %s: %s", path, e)

    def get_window_length(self, symbol: str) -> int:
        return self._window_lengths.get(symbol.upper(), 12)

    def push_bar(self, symbol: str, bar: Bar) -> None:
        """Push a newly closed bar into the store, applying context_policy and quality checks."""
        sym = symbol.upper()
        window_len = self.get_window_length(sym)

        if sym not in self._buffers:
            self._buffers[sym] = deque(maxlen=window_len)
            self._clean_streak[sym] = 0

        bar_date = bar.bar_end_utc.date()
        bar_session = bar.session_id

        # 1. Check corporate action on bar date
        if (sym, bar_date) in self.corporate_actions:
            action = self.corporate_actions[(sym, bar_date)]
            logger.info("Corporate action %s for %s on %s", action.event_type, sym, bar_date)
            if action.event_type == "halt":
                self.invalidate(sym, reason=f"Corporate action halt: {action.description}")
                return

        # 2. Check context reset policies
        last_date = self._last_dates.get(sym)
        last_session = self._last_sessions.get(sym)

        # Day rollover check
        if last_date is not None and bar_date != last_date:
            if self.context_policy != "carry_over_day":
                self.invalidate(sym, reason=f"Day transition {last_date} -> {bar_date}")

        # Lunch break / session transition check
        elif last_session is not None and bar_session != last_session:
            if self.context_policy == "intraday_reset":
                self.invalidate(sym, reason=f"Session transition {last_session} -> {bar_session}")

        self._last_dates[sym] = bar_date
        self._last_sessions[sym] = bar_session

        # 3. Quality status check
        if bar.quality_status != QualityStatus.OK:
            self.invalidate(sym, reason=f"Quality status {bar.quality_status.value}")
            return

        # 4. Valid clean bar
        self._buffers[sym].append(bar)
        self._clean_streak[sym] = min(window_len, self._clean_streak.get(sym, 0) + 1)

    def get_context(self, symbol: str) -> List[Bar]:
        """Return the current lookback window of past bars (at most N bars)."""
        sym = symbol.upper()
        if sym not in self._buffers:
            return []
        return list(self._buffers[sym])

    def is_ready(self, symbol: str) -> bool:
        """Return True if store has accumulated exactly N clean consecutive bars."""
        sym = symbol.upper()
        window_len = self.get_window_length(sym)
        return (
            sym in self._buffers
            and len(self._buffers[sym]) == window_len
            and self._clean_streak.get(sym, 0) >= window_len
        )

    def invalidate(self, symbol: str, reason: str = "") -> None:
        """Clear context window and reset warm-up counter."""
        sym = symbol.upper()
        if sym in self._buffers:
            self._buffers[sym].clear()
        self._clean_streak[sym] = 0
        logger.debug("Context window invalidated for %s: %s", sym, reason)

    def snapshot(self) -> Dict[str, Any]:
        """Serialize current in-memory state for recovery or checkpointing."""
        state = {
            "context_policy": self.context_policy,
            "clean_streak": dict(self._clean_streak),
            "last_sessions": dict(self._last_sessions),
            "last_dates": {sym: d.isoformat() for sym, d in self._last_dates.items()},
            "buffers": {},
        }
        for sym, dq in self._buffers.items():
            state["buffers"][sym] = [
                {
                    "symbol": b.symbol,
                    "bar_start_utc": b.bar_start_utc.isoformat(),
                    "bar_end_utc": b.bar_end_utc.isoformat(),
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "volume": b.volume,
                    "is_complete": b.is_complete,
                    "minute_status": [m.value for m in b.minute_status],
                    "quality_status": b.quality_status.value,
                    "close_reason": b.close_reason,
                    "session_id": b.session_id,
                    "period": b.period,
                }
                for b in dq
            ]
        return state

    def restore(self, state: Dict[str, Any]) -> None:
        """Restore in-memory state from snapshot."""
        self.context_policy = state.get("context_policy", self.context_policy)
        self._clean_streak = {sym: int(v) for sym, v in state.get("clean_streak", {}).items()}
        self._last_sessions = dict(state.get("last_sessions", {}))
        self._last_dates = {sym: date.fromisoformat(d) for sym, d in state.get("last_dates", {}).items()}

        self._buffers.clear()
        for sym, bar_list in state.get("buffers", {}).items():
            window_len = self.get_window_length(sym)
            dq: Deque[Bar] = deque(maxlen=window_len)
            for d in bar_list:
                bar = Bar(
                    symbol=d["symbol"],
                    bar_start_utc=datetime.fromisoformat(d["bar_start_utc"]),
                    bar_end_utc=datetime.fromisoformat(d["bar_end_utc"]),
                    open=float(d["open"]),
                    high=float(d["high"]),
                    low=float(d["low"]),
                    close=float(d["close"]),
                    volume=int(d["volume"]),
                    is_complete=bool(d["is_complete"]),
                    minute_status=tuple(MinuteStatus(m) for m in d["minute_status"]),
                    quality_status=QualityStatus(d["quality_status"]),
                    close_reason=d["close_reason"],
                    session_id=d.get("session_id", ""),
                    period=d.get("period", ""),
                )
                dq.append(bar)
            self._buffers[sym] = dq

    @classmethod
    def rebuild_from_tape(
        cls,
        target_date: date,
        tape_dir: Path | str,
        source: str,
        aggregator_factory: Callable[[], Any],
        symbols: Optional[List[str]] = None,
        config: Optional[LiveConfig] = None,
    ) -> MemoryStateStore:
        """Replay recorded tape up to target_date to rebuild exact state."""
        records = TapeReader.read_day(tape_dir, target_date, source)
        store = cls(config=config)
        aggregator = aggregator_factory()

        for rec in records:
            payload = rec.payload
            t_event = datetime.fromisoformat(rec.event_ts_utc)
            t_recv = datetime.fromisoformat(rec.recv_ts_utc)
            if hasattr(aggregator.clock, "set_time"):
                aggregator.clock.set_time(t_recv)

            from .models import RawEvent
            ev = RawEvent(
                seq=rec.seq,
                symbol=payload.get("symbol", ""),
                event_time_utc=t_event,
                recv_time_utc=t_recv,
                source=rec.source,
                payload=payload,
            )
            closed_bars = aggregator.process_event(ev)
            for cb in closed_bars:
                store.push_bar(cb.bar.symbol, cb.bar)

        # Final flush of aggregator
        for cb in aggregator.flush():
            store.push_bar(cb.bar.symbol, cb.bar)

        return store
