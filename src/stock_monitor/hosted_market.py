"""Market views shared by the hosted Monitor and price-only Replay."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from threading import Lock
from time import monotonic

from fastapi import APIRouter, HTTPException, Query

from stock_monitor.live import market_candles, vietstock_board

router = APIRouter(prefix="/api/monitor")
SYMBOL = Query("FPT", pattern=r"^[A-Z0-9]{2,8}$")
REPLAY_SYMBOLS = ("FPT", "HPG", "VCB")
_lock = Lock()
_expires = 0
_catalog = {}
_sessions = {}


def session_rows(symbol):
    rows = market_candles.fetch_candles(symbol, "5m")
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    sessions = {}
    for row in rows:
        timestamp = row["timestamp"]
        if timestamp[:19] > cutoff[:19] or row["close"] <= 0:
            continue
        # The provider returns UTC stamps. Vietnamese equity sessions never cross UTC midnight.
        day = timestamp[:10]
        bar = dict(row, symbol=symbol, session_id=day, segment_id=day + ("-am" if timestamp[11:13] < "06" else "-pm"))
        sessions.setdefault(day, {})[timestamp] = bar
    return {day: [bars[t] for t in sorted(bars)] for day, bars in sessions.items()}


def market_catalog():
    global _expires, _catalog, _sessions
    with _lock:
        if monotonic() < _expires:
            return _catalog
        with ThreadPoolExecutor(max_workers=len(REPLAY_SYMBOLS)) as pool:
            sessions = dict(zip(REPLAY_SYMBOLS, pool.map(session_rows, REPLAY_SYMBOLS)))
        calendars = [set(days) for days in sessions.values() if days]
        days = sorted(set.intersection(*calendars)) if calendars else []
        symbols = [s for s in REPLAY_SYMBOLS if sessions[s]]
        # A catalog fingerprint ties peer frames to one consistent data snapshot.
        digest = sha256(json.dumps(sessions, sort_keys=True).encode()).hexdigest()
        _sessions = sessions
        _catalog = {"available": bool(days), "symbols": symbols, "sessions": days,
                    "models": {"Chỉ xem giá": "price"}, "default_model": "price",
                    "peer_manifest_by_symbol": dict.fromkeys(symbols, digest)}
        _expires = monotonic() + 180
        return _catalog


def market_tape(symbol, session, model):
    market_catalog()
    with _lock:
        if model != "price" or symbol not in _catalog["symbols"] or session not in _catalog["sessions"]:
            raise ValueError("Phiên giá chưa có dữ liệu.")
        rows = _sessions[symbol][session]
        digest = _catalog["peer_manifest_by_symbol"][symbol]
    return {"source": "market", "symbol": symbol, "session": session, "model": model,
            "source_mode": "HISTORICAL_REPLAY", "live": False, "model_scores_included": False,
            "model_scoring_available": False, "provenance": {"manifest_sha256": digest},
            "frames": [{"step": n, "as_of": row["timestamp"], "bars": rows[:n]} for n, row in enumerate(rows, 1)]}


@router.get("")
@router.get("/gru6")
def monitor(symbol: str = SYMBOL):
    sessions = session_rows(symbol)
    day = max(sessions) if sessions else None
    bars = sessions.get(day, [])
    return {"symbol": symbol, "calendar_date": day, "source_mode": "MARKET_PRICES" if bars else "NO_SESSION",
            "state": "MARKET_PRICES" if bars else "NOT_STARTED", "bars": bars, "events": [],
            "forecasts": [], "outcomes": [], "operator_status": {}, "live_certified": False}


@router.get("/candles")
def candles(symbol: str = SYMBOL, tf: str = "5m"):
    if tf not in market_candles.RESOLUTIONS:
        raise HTTPException(400, "Khung thời gian không hợp lệ.")
    bars = market_candles.fetch_candles(symbol, tf)
    return {"symbol": symbol, "tf": tf, "source": "entrade" if bars else "unavailable", "bars": bars}


@router.get("/vietstock")
def board():
    return vietstock_board.fetch_board()


@router.get("/quotes")
def quotes():
    snapshot = board()
    return {s: {"close": q["close"], "change": q["change_pct"], "timestamp": snapshot["fetched_at"]}
            for s, q in snapshot["quotes"].items() if q.get("close")}


@router.get("/overview")
def overview():
    return [dict(quote, symbol=s, status="Chưa chấm mô hình", alert_count=None, threshold=None)
            for s, quote in quotes().items()]
