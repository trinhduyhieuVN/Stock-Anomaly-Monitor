"""Base protocol and capability declarations for market data provider adapters.

Per LIVE-02:
- Does NOT implement any real external provider yet.
- Defines ProviderAdapter protocol and capabilities (backfill, session state).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, List, Optional, Protocol, runtime_checkable

from ..models import RawEvent


@dataclass(frozen=True)
class ProviderCapabilities:
    """Declared capabilities of a market data provider."""
    name: str
    has_backfill: bool = False
    has_session_state: bool = False
    event_type: str = "1m_bar"  # "1m_bar" or "tick"


@runtime_checkable
class ProviderAdapter(Protocol):
    """Protocol translating provider-specific payload format into unified RawEvent."""

    @property
    def capabilities(self) -> ProviderCapabilities:
        ...

    def parse(self, raw_message: Any) -> RawEvent:
        """Parse raw provider message into standardized RawEvent."""
        ...

    def backfill(
        self,
        symbol: str,
        start_utc: datetime,
        end_utc: datetime,
    ) -> List[RawEvent]:
        """Optional backfill capability for missing historical events."""
        ...
