"""Display-only market candles from entrade; no scoring, alerts or persistence."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import threading
import time
import urllib.request

BASE_URL = "https://services.entrade.com.vn/chart-api/v2/ohlcs/stock"
RESOLUTIONS = {"1m": "1", "5m": "5", "30m": "30", "1H": "1H", "1D": "1D"}
WINDOW_DAYS = {"1m": 10, "5m": 30, "30m": 60, "1H": 180, "1D": 365}
CACHE_TTL_SECONDS = 60.0
CACHE_MAX_ENTRIES = 128
TIMEOUT_SECONDS = 5.0

_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}
_lock = threading.Lock()


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def _get_json(url: str, timeout: float) -> dict:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _download(symbol: str, tf: str, now: datetime | None) -> list[dict]:
    end = now or datetime.now(timezone.utc)
    start = end - timedelta(days=WINDOW_DAYS[tf])
    url = (f"{BASE_URL}?from={int(start.timestamp())}&to={int(end.timestamp())}"
           f"&symbol={symbol}&resolution={RESOLUTIONS[tf]}")
    try:
        payload = _get_json(url, TIMEOUT_SECONDS)
        stamps = payload.get("t")
        opens, highs, lows, closes, volumes = (payload.get(k) for k in ("o", "h", "l", "c", "v"))
        if not stamps:
            return []
        bars = []
        for i, stamp in enumerate(stamps):
            bars.append({
                "timestamp": datetime.fromtimestamp(int(stamp), tz=timezone.utc).isoformat().replace("+00:00", "Z"),
                "open": round(float(opens[i]) * 1000.0, 1),
                "high": round(float(highs[i]) * 1000.0, 1),
                "low": round(float(lows[i]) * 1000.0, 1),
                "close": round(float(closes[i]) * 1000.0, 1),
                "volume": int(volumes[i] or 0),
            })
        return bars
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        return []


def fetch_candles(symbol: str, tf: str, now: datetime | None = None) -> list[dict]:
    """Return VND candles for a display interval; empty when the provider fails."""
    if tf not in RESOLUTIONS:
        raise ValueError(f"Unsupported timeframe: {tf}")
    key = (symbol, tf)
    with _lock:
        cached = _cache.get(key)
        if cached is not None and time.monotonic() - cached[0] < CACHE_TTL_SECONDS:
            return cached[1]
    bars = _download(symbol, tf, now)
    if bars:
        with _lock:
            if len(_cache) >= CACHE_MAX_ENTRIES:
                _cache.clear()
            _cache[key] = (time.monotonic(), bars)
    return bars
