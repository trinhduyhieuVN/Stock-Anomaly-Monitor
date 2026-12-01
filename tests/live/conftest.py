"""Pytest configuration and isolation fixtures for tests/live/.

Enforces System Context Rule D:
- No real network access outside loopback (127.0.0.1, ::1, localhost).
- FakeClock for deterministic time manipulation without real sleeping.
- Custom markers for soak, slow, and benchmark.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import socket
from typing import Any
import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "slow: marks tests as slow-running")
    config.addinivalue_line("markers", "soak: marks tests as soak/long duration simulation")
    config.addinivalue_line("markers", "benchmark: marks tests as performance benchmarks")


class FakeClock:
    """Deterministic time provider satisfying interfaces.Clock."""
    def __init__(self, start_utc: datetime | None = None) -> None:
        if start_utc is None:
            self._current = datetime(2026, 10, 14, 9, 15, 0, tzinfo=timezone.utc)
        else:
            if start_utc.tzinfo != timezone.utc:
                raise ValueError("start_utc must have timezone.utc")
            self._current = start_utc

    def now_utc(self) -> datetime:
        return self._current

    def set_time(self, new_utc: datetime) -> None:
        if new_utc.tzinfo != timezone.utc:
            raise ValueError("new_utc must have timezone.utc")
        self._current = new_utc

    def advance(self, seconds: float) -> None:
        self._current += timedelta(seconds=seconds)

    async def sleep(self, seconds: float) -> None:
        self.advance(seconds)
        # Yield to event loop to allow concurrent tasks to progress
        await asyncio.sleep(0)


@pytest.fixture
def fake_clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(autouse=True)
def block_external_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guard preventing socket getaddrinfo calls to external domains."""
    orig_getaddrinfo = socket.getaddrinfo
    allowed_hosts = {"127.0.0.1", "localhost", "::1"}

    def guarded_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if host not in allowed_hosts:
            raise RuntimeError(
                f"INTERNET SOCKET ACCESS FORBIDDEN in tests/live: attempted lookup of '{host}'"
            )
        return orig_getaddrinfo(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)
