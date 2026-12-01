"""Contract tests for display-only market candles (no network, no scoring)."""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from stock_monitor.live import market_candles
from stock_monitor.live.api.app import create_app
from stock_monitor.live.market_candles import fetch_candles


@pytest.fixture(autouse=True)
def _clear_cache():
    market_candles.clear_cache()
    yield
    market_candles.clear_cache()


def test_fetch_candles_maps_resolution_and_scales_to_vnd(monkeypatch):
    seen = {}

    def fake_get_json(url, timeout):
        seen["url"] = url
        return {"t": [1730000000], "o": [57.1], "h": [57.5], "l": [56.9], "c": [57.4], "v": [12345]}

    monkeypatch.setattr(market_candles, "_get_json", fake_get_json)
    bars = fetch_candles("FPT", "1H", now=datetime(2026, 10, 29, 3, 0, tzinfo=timezone.utc))
    assert "resolution=1H" in seen["url"]
    assert bars == [{"timestamp": "2024-10-27T03:33:20Z", "open": 57100.0, "high": 57500.0,
                     "low": 56900.0, "close": 57400.0, "volume": 12345}]


def test_fetch_candles_returns_empty_on_provider_error(monkeypatch):
    def boom(url, timeout):
        raise OSError("offline")

    monkeypatch.setattr(market_candles, "_get_json", boom)
    assert fetch_candles("FPT", "1m") == []


def test_fetch_candles_caches_within_ttl(monkeypatch):
    calls = []

    def fake_get_json(url, timeout):
        calls.append(url)
        return {"t": [1730000000], "o": [57.1], "h": [57.5], "l": [56.9], "c": [57.4], "v": [1]}

    monkeypatch.setattr(market_candles, "_get_json", fake_get_json)
    fetch_candles("FPT", "30m")
    fetch_candles("FPT", "30m")
    assert len(calls) == 1


def test_candles_endpoint_reports_source_and_bars(monkeypatch):
    monkeypatch.setattr(market_candles, "fetch_candles",
                        lambda symbol, tf, now=None: [{"timestamp": "2026-10-29T02:00:00Z", "open": 57.0,
                                                       "high": 57.2, "low": 56.9, "close": 57.1, "volume": 10}])
    client = TestClient(create_app(engine=SimpleNamespace()))
    resp = client.get("/api/monitor/candles", params={"symbol": "FPT", "tf": "1m"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["source"] == "entrade" and body["symbol"] == "FPT" and body["tf"] == "1m"
    assert body["fetched_at_utc"].endswith("Z")
    assert len(body["bars"]) == 1


def test_candles_endpoint_marks_unavailable_and_rejects_bad_input(monkeypatch):
    monkeypatch.setattr(market_candles, "fetch_candles", lambda symbol, tf, now=None: [])
    client = TestClient(create_app(engine=SimpleNamespace()))
    resp = client.get("/api/monitor/candles", params={"symbol": "FPT", "tf": "1H"})
    assert resp.status_code == 200 and resp.json()["source"] == "unavailable"
    assert client.get("/api/monitor/candles", params={"symbol": "fp t", "tf": "1H"}).status_code == 400
    assert client.get("/api/monitor/candles", params={"symbol": "FPT", "tf": "15m"}).status_code == 400
