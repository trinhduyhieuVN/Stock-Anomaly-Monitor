"""Frozen dataclasses and domain models for live streaming monitor.

Following CONTRACT.md: All models are immutable and enforce explicit UTC timestamps.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Optional, Tuple


class QualityStatus(str, Enum):
    OK = "ok"
    INSUFFICIENT_DATA = "insufficient_data"
    HALTED = "halted"
    STALE_FEED = "stale_feed"
    UNVERIFIED = "unverified"


class MinuteStatus(str, Enum):
    PRESENT = "present"
    NO_TRADE_CONFIRMED = "no_trade_confirmed"
    MISSING = "missing"


def _check_utc(dt: datetime, name: str) -> None:
    if not isinstance(dt, datetime):
        raise TypeError(f"{name} must be a datetime, got {type(dt)}")
    if dt.tzinfo is None or dt.tzinfo != timezone.utc:
        raise ValueError(f"{name} must explicitly have timezone.utc, got {dt.tzinfo}")


@dataclass(frozen=True)
class RawEvent:
    """An untouched incoming market event from streamer/tape."""
    seq: int
    symbol: str
    event_time_utc: datetime
    recv_time_utc: datetime
    payload: Dict[str, Any]
    source: str = "VCI"

    def __post_init__(self) -> None:
        _check_utc(self.event_time_utc, "event_time_utc")
        _check_utc(self.recv_time_utc, "recv_time_utc")


@dataclass(frozen=True)
class Bar:
    """Standard 5-minute OHLCV bar bounded by [bar_start_utc, bar_end_utc)."""
    symbol: str
    bar_start_utc: datetime
    bar_end_utc: datetime
    open: float
    high: float
    low: float
    close: float
    volume: int
    is_complete: bool
    minute_status: Tuple[MinuteStatus, ...]
    quality_status: QualityStatus
    close_reason: str  # "watermark" | "deadline"
    session_id: str = ""
    period: str = ""

    def __post_init__(self) -> None:
        _check_utc(self.bar_start_utc, "bar_start_utc")
        _check_utc(self.bar_end_utc, "bar_end_utc")
        if self.bar_end_utc <= self.bar_start_utc:
            raise ValueError(f"bar_end_utc ({self.bar_end_utc}) must be > bar_start_utc ({self.bar_start_utc})")
        if self.quality_status == QualityStatus.OK:
            if not (self.low <= self.open <= self.high and self.low <= self.close <= self.high):
                raise ValueError("Invalid OHLC ordering for OK bar")
            if self.open <= 0 or self.high <= 0 or self.low <= 0 or self.close <= 0:
                raise ValueError("Prices must be positive for OK bar")
            if self.volume < 0:
                raise ValueError("Volume must be non-negative")


@dataclass(frozen=True)
class BarClosedEvent:
    """Emitted by BarAggregator when a 5m bar is finalized."""
    bar: Bar
    emitted_at_utc: datetime
    watermark_utc: datetime
    recv_ts_closing_event: Optional[datetime] = None
    missing_minutes: Tuple[int, ...] = ()

    def __post_init__(self) -> None:
        _check_utc(self.emitted_at_utc, "emitted_at_utc")
        _check_utc(self.watermark_utc, "watermark_utc")
        if self.recv_ts_closing_event is not None:
            _check_utc(self.recv_ts_closing_event, "recv_ts_closing_event")

    @property
    def is_complete(self) -> bool:
        return self.bar.is_complete

    @property
    def quality_status(self) -> QualityStatus:
        return self.bar.quality_status

    @property
    def minute_status(self) -> Tuple[MinuteStatus, ...]:
        return self.bar.minute_status

    @property
    def close_reason(self) -> str:
        return self.bar.close_reason


@dataclass(frozen=True)
class LateArrivalEvent:
    """Emitted when an event arrives after its target 5m bar has already closed."""
    symbol: str
    event: RawEvent
    bar_end_utc: datetime
    closed_at_utc: datetime
    arrived_at_utc: datetime
    delay_seconds: float

    def __post_init__(self) -> None:
        _check_utc(self.bar_end_utc, "bar_end_utc")
        _check_utc(self.closed_at_utc, "closed_at_utc")
        _check_utc(self.arrived_at_utc, "arrived_at_utc")


@dataclass(frozen=True)
class ScoreResult:
    """Output of inference engine for a closed bar at T."""
    symbol: str
    target_bar_end_utc: datetime
    is_anomaly: bool
    anomaly_score: float
    threshold_used: float
    anomaly_type: str  # "point" | "segment" | "normal"
    model_version: str
    component_scores: Dict[str, float]
    scored_at_utc: datetime

    def __post_init__(self) -> None:
        _check_utc(self.target_bar_end_utc, "target_bar_end_utc")
        _check_utc(self.scored_at_utc, "scored_at_utc")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "target_bar_end_utc": self.target_bar_end_utc.isoformat(),
            "is_anomaly": self.is_anomaly,
            "anomaly_score": round(float(self.anomaly_score), 6),
            "threshold_used": round(float(self.threshold_used), 6),
            "anomaly_type": self.anomaly_type,
            "model_version": self.model_version,
            "component_scores": self.component_scores,
            "scored_at_utc": self.scored_at_utc.isoformat(),
        }


@dataclass(frozen=True)
class Alert:
    """Alert entity to be stored in Outbox and dispatched."""
    alert_id: str
    symbol: str
    bar_end_utc: datetime
    anomaly_score: float
    threshold: float
    anomaly_type: str
    model_version: str
    quality_status: QualityStatus
    payload: Dict[str, Any]
    created_at_utc: datetime
    suppressed: bool = False
    suppressed_reason: Optional[str] = None

    def __post_init__(self) -> None:
        _check_utc(self.bar_end_utc, "bar_end_utc")
        _check_utc(self.created_at_utc, "created_at_utc")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "symbol": self.symbol,
            "bar_end_utc": self.bar_end_utc.isoformat(),
            "anomaly_score": round(float(self.anomaly_score), 6),
            "threshold": round(float(self.threshold), 6),
            "anomaly_type": self.anomaly_type,
            "model_version": self.model_version,
            "quality_status": self.quality_status.value,
            "suppressed": self.suppressed,
            "suppressed_reason": self.suppressed_reason,
            "created_at_utc": self.created_at_utc.isoformat(),
        }
