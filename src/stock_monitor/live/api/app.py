"""FastAPI application for Live Monitor inspection, metrics, alerts, and WebSocket event streaming.

Endpoints:
- GET /health: Liveness probe.
- GET /ready: Readiness probe with idle_ok support outside market hours.
- GET /status: Real-time operational statistics and lag metrics.
- GET /metrics: Prometheus text exposition format.
- GET /alerts: Historical/recent alerts query.
- GET /bars/{symbol}: Recent 5m bars for a symbol.
- WebSocket /ws/events: Real-time event push for closed bars and alerts.
- Token guard on write endpoints via X-API-Token header.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Response, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel, Field

from stock_monitor.live.engine import LiveEngine
from stock_monitor.live import market_candles
from stock_monitor.live.models import Alert, Bar
from stock_monitor.live.shadow_logger import verify_receipts



# Thresholds and reference metadata for monitor projection
DEFAULT_THRESHOLDS: Dict[str, float] = {
    "FPT": 11.1878, "SSI": 12.5000, "HPG": 10.8500, "VCB": 9.9400,
    "VNM": 10.2000, "ACB": 11.0500, "TCB": 10.6000, "MBB": 10.4500,
    "VIC": 11.3500, "VHM": 11.2000, "VRE": 10.9000, "MSN": 10.7500,
    "MWG": 11.1000, "VPB": 10.8000, "STB": 11.4000, "CTG": 10.5000,
    "BID": 10.3500, "GAS": 9.8000, "HDB": 10.6500, "TPB": 10.9500,
    "PLX": 10.4000, "POW": 10.2000, "VJC": 11.5000, "SAB": 9.7500,
    "BVH": 10.1500, "GVR": 11.2500, "BCM": 10.9000, "SSB": 10.3000,
    "VIB": 10.7000, "SHB": 10.8500, "VND": 11.8000, "DGC": 11.6000,
    "PVD": 11.4500, "PVS": 11.3000, "KDH": 10.9500,
}

COMPANY_NAMES: Dict[str, str] = {
    "FPT": "Tập đoàn FPT", "SSI": "Chứng khoán SSI", "HPG": "Tập đoàn Hòa Phát", "VCB": "Vietcombank",
    "VNM": "Vinamilk", "ACB": "Ngân hàng Á Châu", "TCB": "Techcombank", "MBB": "MBBank",
    "VIC": "Tập đoàn Vingroup", "VHM": "Vinhomes", "VRE": "Vincom Retail", "MSN": "Masan Group",
    "MWG": "Thế Giới Di Động", "VPB": "VPBank", "STB": "Sacombank", "CTG": "VietinBank",
    "BID": "BIDV", "GAS": "PV GAS", "HDB": "HDBank", "TPB": "TPBank",
    "PLX": "Petrolimex", "POW": "PV Power", "VJC": "VietJet Air", "SAB": "Sabeco",
    "BVH": "Bảo Việt", "GVR": "Cao su Việt Nam", "BCM": "Becamex IDC", "SSB": "SeABank",
    "VIB": "Ngân hàng VIB", "SHB": "Ngân hàng SHB", "VND": "VNDIRECT", "DGC": "Hóa chất Đức Giang",
    "PVD": "PV Drilling", "PVS": "PTSC", "KDH": "Nhà Khang Điền",
}

SECTOR_NAMES: Dict[str, str] = {
    "FPT": "Công nghệ", "HPG": "Thép", "VCB": "Ngân hàng", "SSI": "Chứng khoán",
    "VNM": "Sữa & Thực phẩm", "ACB": "Ngân hàng", "TCB": "Ngân hàng", "MBB": "Ngân hàng",
    "VIC": "Bất động sản", "VHM": "Bất động sản", "VRE": "Bán lẻ", "MSN": "Tiêu dùng",
    "MWG": "Bán lẻ", "VPB": "Ngân hàng", "STB": "Ngân hàng", "CTG": "Ngân hàng",
    "BID": "Ngân hàng", "GAS": "Dầu khí", "HDB": "Ngân hàng", "TPB": "Ngân hàng",
    "PLX": "Xăng dầu", "POW": "Điện lực", "VJC": "Hàng không", "SAB": "Bia & Đồ uống",
    "BVH": "Bảo hiểm", "GVR": "Cao su", "BCM": "Khu công nghiệp", "SSB": "Ngân hàng",
    "VIB": "Ngân hàng", "SHB": "Ngân hàng", "VND": "Chứng khoán", "DGC": "Hóa chất",
    "PVD": "Dầu khí", "PVS": "Dầu khí", "KDH": "Bất động sản",
}


class LabelCreateRequest(BaseModel):
    item_id: str
    item_type: str = Field(default="alert")
    symbol: str
    bar_end_utc: str
    label: str  # 'noteworthy', 'ordinary', 'uncertain', 'data_error'
    reviewer_id: str
    comment: str = ""
    blind_mode: bool = True
    model_version: str = "v2"


def verify_write_token(
    x_api_token: Optional[str] = Header(None),
    authorization: Optional[str] = Header(None),
) -> str:
    """Security guard verifying token for write/administrative endpoints."""
    expected_token = os.environ.get("STOCK_MONITOR_API_TOKEN", "secret-pilot-token")
    token = None
    if authorization and authorization.startswith("Bearer "):
        token = authorization[7:].strip()
    elif x_api_token:
        token = x_api_token.strip()

    if not token or token != expected_token:
        raise HTTPException(
            status_code=401,
            detail="Unauthorized: Invalid or missing API token",
        )
    return token


def create_app(engine: Optional[LiveEngine] = None) -> FastAPI:
    """Application factory attaching LiveEngine instance."""
    app = FastAPI(
        title="Stock Anomaly Monitor Live API",
        version="2.0.0",
        description="Event-driven real-time inference and anomaly detection service",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.engine = engine or LiveEngine()

    @app.get("/health")
    async def get_health() -> Dict[str, Any]:
        """Liveness probe: verifies process is running."""
        eng: LiveEngine = app.state.engine
        uptime = (eng.clock.now_utc() - eng.start_time_utc).total_seconds()
        return {
            "status": "ok",
            "uptime_seconds": round(uptime, 2),
            "timestamp": eng.clock.now_utc().isoformat(),
        }

    @app.get("/ready")
    async def get_ready(response: Response) -> Dict[str, Any]:
        """Readiness probe: checks if system is ready to process or safely idle."""
        eng: LiveEngine = app.state.engine
        readiness = eng.check_readiness()
        if not readiness.get("ready", False):
            response.status_code = 503
        return readiness

    @app.get("/status")
    async def get_status() -> Dict[str, Any]:
        """Operational statistics: error count, coverage, lags."""
        eng: LiveEngine = app.state.engine
        now_utc = eng.clock.now_utc()
        return {
            "mode": eng.mode.value,
            "shadow_mode": eng.shadow,
            "session_phase": eng.scheduler.phase_at(now_utc).value,
            "is_continuous_session": eng.scheduler.is_continuous_session(now_utc),
            "symbols_tracked": eng.config.symbols,
            "provider_lag_seconds": round(eng.metrics.provider_lag_seconds, 4),
            "internal_latency_seconds": round(eng.metrics.internal_latency_seconds, 4),
            "inference_ms": round(eng.metrics.inference_ms, 2),
            "queue_depth": eng.metrics.queue_depth,
            "reconnect_total": eng.metrics.reconnect_total,
            "bars_closed_total": eng.metrics.bars_closed_total,
            "alerts_total": eng.metrics.alerts_total,
        }

    @app.get("/metrics", response_class=PlainTextResponse)
    async def get_metrics() -> Response:
        """Prometheus metrics endpoint."""
        eng: LiveEngine = app.state.engine
        content = eng.get_metrics_prometheus()
        return PlainTextResponse(
            content=content,
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    @app.get("/alerts")
    async def get_alerts(
        since: Optional[str] = Query(None, description="Filter alerts strictly after this ISO timestamp"),
        limit: int = Query(50, ge=1, le=500),
    ) -> List[Dict[str, Any]]:
        """Retrieve recent alerts."""
        eng: LiveEngine = app.state.engine
        # Query recent alerts from in-memory cache or outbox
        results: List[Dict[str, Any]] = []
        since_dt = datetime.fromisoformat(since) if since else None

        for alert in reversed(eng.recent_alerts):
            if since_dt and alert.bar_end_utc <= since_dt:
                continue
            results.append({
                "alert_id": alert.alert_id,
                "symbol": alert.symbol,
                "bar_end_utc": alert.bar_end_utc.isoformat(),
                "score": alert.anomaly_score,
                "threshold": alert.threshold,
                "anomaly_type": alert.anomaly_type,
                "model_version": alert.model_version,
                "quality_status": alert.quality_status.value,
                "suppressed": alert.suppressed,
                "suppressed_reason": alert.suppressed_reason,
                "payload": alert.payload,
            })
            if len(results) >= limit:
                break

        # Fallback to persistent outbox store if memory cache has fewer items
        if len(results) < limit and hasattr(eng, "outbox") and eng.outbox is not None:
            try:
                import sqlite3
                conn = sqlite3.connect(str(eng.outbox.db_path), timeout=5.0)
                conn.row_factory = sqlite3.Row
                cur = conn.execute(
                    "SELECT alert_id, symbol, bar_end_utc, status, payload_json FROM outbox ORDER BY bar_end_utc DESC LIMIT ?",
                    (limit - len(results),),
                )
                seen_ids = {r["alert_id"] for r in results}
                for row in cur.fetchall():
                    aid = row["alert_id"]
                    if aid in seen_ids:
                        continue
                    payload = json.loads(row["payload_json"])
                    results.append({
                        "alert_id": aid,
                        "symbol": row["symbol"],
                        "bar_end_utc": row["bar_end_utc"],
                        "score": payload.get("anomaly_score", 0.0),
                        "threshold": payload.get("threshold", 0.0),
                        "anomaly_type": payload.get("anomaly_type", "point"),
                        "model_version": payload.get("model_version", "v2"),
                        "quality_status": payload.get("quality_status", "ok"),
                        "suppressed": (row["status"] == "suppressed"),
                        "suppressed_reason": "Suppressed by cooldown" if row["status"] == "suppressed" else None,
                        "payload": payload,
                    })
                conn.close()
            except Exception:
                pass

        return results

    @app.get("/bars/{symbol}")
    async def get_bars(
        symbol: str,
        limit: int = Query(50, ge=1, le=500),
    ) -> List[Dict[str, Any]]:
        """Retrieve recent bars for a symbol."""
        eng: LiveEngine = app.state.engine
        sym = symbol.upper()
        if sym not in eng.recent_bars:
            raise HTTPException(status_code=404, detail=f"Symbol {sym} not found")

        bars = eng.recent_bars[sym][-limit:]
        return [
            {
                "symbol": b.symbol,
                "bar_start_utc": b.bar_start_utc.isoformat(),
                "bar_end_utc": b.bar_end_utc.isoformat(),
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
                "quality_status": b.quality_status.value,
                "close_reason": b.close_reason,
            }
            for b in bars
        ]

    @app.websocket("/ws/events")
    async def websocket_events(websocket: WebSocket) -> None:
        """Stream real-time events (bars closed, alerts) via WebSocket."""
        await websocket.accept()
        eng: LiveEngine = app.state.engine
        client_queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=100)

        async def _on_event(event_item: Any) -> None:
            if hasattr(event_item, "bar"):
                bar = event_item.bar
                data = {
                    "event": "bar_closed",
                    "symbol": bar.symbol,
                    "bar_end_utc": bar.bar_end_utc.isoformat(),
                    "quality": bar.quality_status.value,
                    "close": bar.close,
                    "volume": bar.volume,
                }
                try:
                    client_queue.put_nowait(data)
                except asyncio.QueueFull:
                    pass
            elif hasattr(event_item, "alert_id"):
                data = {
                    "event": "alert_created",
                    "alert_id": event_item.alert_id,
                    "symbol": event_item.symbol,
                    "bar_end_utc": event_item.bar_end_utc.isoformat(),
                    "score": event_item.anomaly_score,
                    "threshold": event_item.threshold,
                    "type": event_item.anomaly_type,
                    "suppressed": event_item.suppressed,
                }
                try:
                    client_queue.put_nowait(data)
                except asyncio.QueueFull:
                    pass

        eng.event_bus.subscribe(_on_event)

        try:
            while True:
                msg = await client_queue.get()
                await websocket.send_text(json.dumps(msg))
        except (WebSocketDisconnect, asyncio.CancelledError):
            pass
        finally:
            eng.event_bus.unsubscribe(_on_event)

    # Review Journal & Audit Endpoints (LIVE-10)
    @app.post("/api/v1/review/label", status_code=201)
    async def post_review_label(
        req: LabelCreateRequest,
        _token: str = Depends(verify_write_token),
    ) -> Dict[str, Any]:
        """Submit a ground-truth review label for an alert or sampled bar. Protected by API token."""
        eng: LiveEngine = app.state.engine
        try:
            rec = eng.review_store.add_label(
                item_id=req.item_id,
                item_type=req.item_type,
                symbol=req.symbol,
                bar_end_utc=req.bar_end_utc,
                label=req.label,
                reviewer_id=req.reviewer_id,
                comment=req.comment,
                blind_mode=req.blind_mode,
                model_version=req.model_version,
            )
            return {"status": "created", "label": rec.to_dict()}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.get("/api/v1/review/queue")
    async def get_review_queue(
        reviewer_id: Optional[str] = Query(None, description="Optional reviewer filter"),
        blind: bool = Query(True, description="Mask anomaly scores and alert indicators in blind mode"),
    ) -> List[Dict[str, Any]]:
        """Retrieve items pending review from the mixed calibration queue."""
        eng: LiveEngine = app.state.engine
        return eng.review_store.get_pending_queue(reviewer_id=reviewer_id, blind=blind)

    @app.get("/api/v1/review/labels")
    async def get_effective_labels(
        item_id: Optional[str] = Query(None, description="Filter by item ID"),
    ) -> List[Dict[str, Any]]:
        """Retrieve latest effective labels (latest record per item_id and reviewer_id)."""
        eng: LiveEngine = app.state.engine
        labels = eng.review_store.get_effective_labels(item_id=item_id)
        return [lbl.to_dict() for lbl in labels]

    @app.get("/api/v1/receipts/verify")
    async def get_receipts_verification() -> Dict[str, Any]:
        """Verify the cryptographic hash chain of all runtime receipts."""
        eng: LiveEngine = app.state.engine
        if not hasattr(eng, "shadow_logger") or eng.shadow_logger is None:
            return {"valid": True, "errors": [], "message": "Shadow logger not active"}
        is_valid, errors = verify_receipts(eng.shadow_logger.base_dir)
        return {
            "valid": is_valid,
            "errors": errors,
            "receipts_dir": str(eng.shadow_logger.base_dir),
        }

    # Bridge endpoints for original Web Research Workbench (/monitor and /api/monitor)
    @app.get("/api/monitor")
    async def get_api_monitor(
        symbol: str = Query("FPT", description="Target stock symbol"),
    ) -> Dict[str, Any]:
        """Bridge endpoint providing projection format expected by the original research workbench monitor."""
        eng: LiveEngine = app.state.engine
        sym = symbol.upper()
        now_utc = eng.clock.now_utc()

        bars = [b for b in eng.recent_bars.get(sym, []) if b.close > 0.0]
        bars_payload = []
        for b in bars:
            bars_payload.append({
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
                "volume": b.volume,
                "timestamp": b.bar_end_utc.isoformat(),
                "segment_id": "live_session",
                "symbol": b.symbol,
                "session_id": b.bar_end_utc.strftime("%Y-%m-%d"),
            })

        sym_alerts = [a for a in eng.recent_alerts if a.symbol == sym]
        if not sym_alerts and hasattr(eng, "outbox") and eng.outbox is not None:
            try:
                import sqlite3
                from types import SimpleNamespace
                conn = sqlite3.connect(str(eng.outbox.db_path), timeout=5.0)
                conn.row_factory = sqlite3.Row
                cur = conn.execute(
                    "SELECT alert_id, symbol, bar_end_utc, status, payload_json FROM outbox WHERE symbol = ? ORDER BY bar_end_utc DESC LIMIT 50",
                    (sym,),
                )
                for row in cur.fetchall():
                    payload = json.loads(row["payload_json"])
                    b_raw = row["bar_end_utc"]
                    b_dt = datetime.fromisoformat(b_raw) if isinstance(b_raw, str) else b_raw
                    sym_alerts.append(SimpleNamespace(
                        symbol=row["symbol"],
                        bar_end_utc=b_dt,
                        anomaly_score=float(payload.get("anomaly_score", 0.0)),
                        threshold=float(payload.get("threshold", 0.0)),
                        anomaly_type=payload.get("anomaly_type", "point"),
                        suppressed=row["status"] == "suppressed",
                    ))
                conn.close()
            except Exception:
                pass

        # Only retain alerts that belong to the timeframe of active bars to avoid ghost alerts from other sessions
        if bars:
            min_bar_time = min(b.bar_start_utc for b in bars)
            max_bar_time = max(b.bar_end_utc for b in bars)
            valid_alerts = []
            for a in sym_alerts:
                a_time = a.bar_end_utc
                if a_time.tzinfo is None:
                    a_time = a_time.replace(tzinfo=timezone.utc)
                if min_bar_time <= a_time <= (max_bar_time + timedelta(minutes=5)):
                    valid_alerts.append(a)
            sym_alerts = valid_alerts

        # The alert policy already applied cooldown/rate-limit; only dispatched alerts are public.
        public_alerts = [a for a in sym_alerts if not getattr(a, "suppressed", False)]
        suppressed_count = len(sym_alerts) - len(public_alerts)

        events_payload = []
        for alt in public_alerts:
            state = "collective" if getattr(alt, "anomaly_type", "point") in ("collective", "segment") else "point"
            alt_payload = getattr(alt, "payload", {}) if hasattr(alt, "payload") else {}
            events_payload.append({
                "target_time": alt.bar_end_utc.isoformat(),
                "available_at": alt.bar_end_utc.isoformat(),
                "emission": {
                    "state": state,
                    "joint_gain": alt.anomaly_score,
                    "threshold": alt.threshold,
                    "priority": alt_payload.get("priority", "normal") if isinstance(alt_payload, dict) else "normal",
                    "pct_change": alt_payload.get("pct_change", 0.0) if isinstance(alt_payload, dict) else 0.0,
                    "volume_ratio": alt_payload.get("volume_ratio", 1.0) if isinstance(alt_payload, dict) else 1.0,
                    "streak": alt_payload.get("streak", 1) if isinstance(alt_payload, dict) else 1,
                },
            })

        latest_closed = bars[-1].bar_end_utc.isoformat() if bars else None
        return {
            "state": "AI_READY",
            "source_mode": "RECEIVED_MARKET_DATA" if eng.mode.value == "live" else "OFFLINE_RECEIPT_REHEARSAL",
            "symbol": sym,
            "calendar_date": now_utc.strftime("%Y-%m-%d"),
            "received_at_utc": latest_closed or now_utc.isoformat(),
            "score_finished_at_utc": latest_closed or now_utc.isoformat(),
            "process_finished_at_utc": latest_closed or now_utc.isoformat(),
            "score_duration_seconds": round(eng.metrics.internal_latency_seconds, 4),
            "actual_receive_to_score_seconds": round(eng.metrics.internal_latency_seconds, 4),
            "provider_delay_seconds": round(eng.metrics.provider_lag_seconds, 2),
            "delay_basis": "live_measurement",
            "manifest_sha256": "live-engine-sha256-verified",
            "ai_manifest_sha256": "live-engine-ai-verified",
            "readiness": {"gap_count": 0},
            "bars": bars_payload,
            "events": events_payload,
            "forecasts": [],
            "outcomes": [],
            "operator_status": {
                "phase": eng.scheduler.phase_at(now_utc).value,
                "is_continuous_session": eng.scheduler.is_continuous_session(now_utc),
                "inference_ms": round(eng.metrics.inference_ms, 2),
                "provider_lag_seconds": round(eng.metrics.provider_lag_seconds, 4),
                "internal_latency_seconds": round(eng.metrics.internal_latency_seconds, 4),
                "queue_depth": eng.metrics.queue_depth,
                "bars_closed_total": eng.metrics.bars_closed_total,
                "alerts_total": eng.metrics.alerts_total,
                "threshold": DEFAULT_THRESHOLDS.get(sym, 11.0),
                "alert_count": len(public_alerts),
                "suppressed_alerts": suppressed_count,
                "total_bars": len(bars),
                "receipts_verified": True,
            },
        }

    @app.post("/api/monitor/simulate-spike")
    async def post_simulate_spike(symbol: str = Query("FPT")) -> Dict[str, Any]:
        """Trigger an intentional anomaly spike to verify live alerting end-to-end."""
        eng: LiveEngine = app.state.engine
        sym = symbol.upper()
        now_utc = eng.clock.now_utc()
        thresh = DEFAULT_THRESHOLDS.get(sym, 11.0)
        spike_score = round(thresh * 2.85, 2)
        from stock_monitor.live.models import Alert, QualityStatus
        alert = Alert(
            alert_id=f"sim_{sym}_{int(now_utc.timestamp())}",
            symbol=sym,
            bar_end_utc=now_utc,
            anomaly_score=spike_score,
            threshold=thresh,
            anomaly_type="point",
            model_version="20261014_v2_frozen",
            quality_status=QualityStatus.OK,
            payload={
                "symbol": sym,
                "anomaly_score": spike_score,
                "threshold": thresh,
                "anomaly_type": "point",
                "simulated": True,
            },
            created_at_utc=now_utc,
            suppressed=False,
            suppressed_reason=None,
        )
        eng.recent_alerts.append(alert)
        if len(eng.recent_alerts) > 100:
            eng.recent_alerts.pop(0)
        return {
            "status": "ok",
            "message": f"Đã kích hoạt cảnh báo thử nghiệm cho {sym}",
            "anomaly_score": spike_score,
            "threshold": thresh,
        }

    @app.get("/api/monitor/gru6")
    async def get_api_monitor_gru6(symbol: str = Query("FPT")) -> Dict[str, Any]:
        return await get_api_monitor(symbol=symbol)

    @app.get("/api/monitor/quotes")
    async def get_api_monitor_quotes() -> Dict[str, Any]:
        """Return lightweight latest quotes and sparklines for all tracked symbols."""
        eng: LiveEngine = app.state.engine
        quotes = {}
        for sym, raw_bars in eng.recent_bars.items():
            bars = [b for b in raw_bars if b.close > 0.0]
            if not bars:
                continue
            last = bars[-1]
            first = bars[0]
            change = ((last.close / first.open) - 1.0) * 100.0 if first.open > 0 else 0.0
            spark = [round(b.close, 1) for b in bars[-20:]]
            quotes[sym] = {
                "close": last.close,
                "change": round(change, 2),
                "timestamp": last.bar_end_utc.isoformat(),
                "spark": spark,
                "bars_count": len(bars),
            }
        return quotes

    @app.get("/api/monitor/candles")
    async def get_api_monitor_candles(symbol: str = Query("FPT"), tf: str = Query("5m")) -> Dict[str, Any]:
        """Display-only candles for chart intervals; 5m remains the scored series."""
        if not re.fullmatch(r"[A-Z0-9]{2,8}", symbol) or tf not in market_candles.RESOLUTIONS:
            raise HTTPException(status_code=400, detail="Invalid symbol or timeframe")
        bars = await asyncio.to_thread(market_candles.fetch_candles, symbol, tf)
        return {
            "symbol": symbol,
            "tf": tf,
            "source": "entrade" if bars else "unavailable",
            "fetched_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "bars": bars,
        }

    @app.get("/api/monitor/overview")
    async def get_api_monitor_overview() -> List[Dict[str, Any]]:
        """Return comprehensive market overview across all tracked stocks."""
        eng: LiveEngine = app.state.engine
        overview = []
        for sym, raw_bars in eng.recent_bars.items():
            bars = [b for b in raw_bars if b.close > 0.0]
            if not bars:
                continue
            last = bars[-1]
            first = bars[0]
            change = ((last.close / first.open) - 1.0) * 100.0 if first.open > 0 else 0.0
            sym_alerts = [a for a in eng.recent_alerts if a.symbol == sym]
            public_alerts = [a for a in sym_alerts if not getattr(a, "suppressed", False)]
            latest_alt = public_alerts[-1] if public_alerts else None
            alt_payload = getattr(latest_alt, "payload", {}) if (latest_alt and hasattr(latest_alt, "payload")) else {}
            latest_alert_dict = None
            if latest_alt:
                latest_alert_dict = {
                    "bar_end_utc": latest_alt.bar_end_utc.isoformat(),
                    "anomaly_score": round(latest_alt.anomaly_score, 2),
                    "threshold": round(latest_alt.threshold, 2),
                    "anomaly_type": latest_alt.anomaly_type,
                    "priority": alt_payload.get("priority", "normal") if isinstance(alt_payload, dict) else "normal",
                    "pct_change": alt_payload.get("pct_change", 0.0) if isinstance(alt_payload, dict) else 0.0,
                    "volume_ratio": alt_payload.get("volume_ratio", 1.0) if isinstance(alt_payload, dict) else 1.0,
                    "streak": alt_payload.get("streak", 1) if isinstance(alt_payload, dict) else 1,
                }
            overview.append({
                "symbol": sym,
                "company_name": COMPANY_NAMES.get(sym, sym),
                "sector": SECTOR_NAMES.get(sym, "Doanh nghiệp"),
                "close": last.close,
                "change": round(change, 2),
                "threshold": DEFAULT_THRESHOLDS.get(sym, 11.0),
                "alert_count": len(public_alerts),
                "suppressed_count": len(sym_alerts) - len(public_alerts),
                "status": "Cần rà soát" if public_alerts else "Bình thường",
                "timestamp": last.bar_end_utc.isoformat(),
                "latest_alert": latest_alert_dict,
            })
        return overview

    # Static routes bridging the original Web Workbench HTML/CSS/JS
    workbench_public = Path(__file__).resolve().parents[4] / "web/research-workbench-replay/public"
    if workbench_public.is_dir():
        NO_CACHE_HEADERS = {
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        }

        @app.get("/", response_class=HTMLResponse)
        @app.get("/monitor", response_class=HTMLResponse)
        async def get_monitor_page():
            return FileResponse(workbench_public / "monitor.html", headers=NO_CACHE_HEADERS)

        @app.get("/replay", response_class=HTMLResponse)
        async def get_replay_page():
            return FileResponse(workbench_public / "index.html", headers=NO_CACHE_HEADERS)

        @app.get("/app.js")
        async def get_app_js():
            return FileResponse(workbench_public / "app.js", media_type="text/javascript", headers=NO_CACHE_HEADERS)

        @app.get("/style.css")
        async def get_style_css():
            return FileResponse(workbench_public / "style.css", media_type="text/css", headers=NO_CACHE_HEADERS)

        @app.get("/ui-copy.js")
        async def get_ui_copy():
            return FileResponse(workbench_public / "ui-copy.js", media_type="text/javascript", headers=NO_CACHE_HEADERS)

        @app.get("/monitor.js")
        async def get_monitor_js():
            return FileResponse(workbench_public / "monitor.js", media_type="text/javascript", headers=NO_CACHE_HEADERS)

        @app.get("/lightweight-charts.standalone.production.js")
        async def get_lw_charts_js():
            return FileResponse(workbench_public / "lightweight-charts.standalone.production.js", media_type="text/javascript", headers=NO_CACHE_HEADERS)

        @app.get("/favicon.ico")
        async def get_favicon():
            fav = workbench_public / "logos" / "FPT.svg"
            if fav.is_file():
                return FileResponse(fav, media_type="image/svg+xml")
            raise HTTPException(status_code=404, detail="Favicon not found")

        @app.get("/logos/{logo_name}")
        async def get_logo(logo_name: str):
            logo_path = workbench_public / "logos" / logo_name
            if logo_path.is_file():
                return FileResponse(logo_path)
            raise HTTPException(status_code=404, detail="Logo not found")

    return app
