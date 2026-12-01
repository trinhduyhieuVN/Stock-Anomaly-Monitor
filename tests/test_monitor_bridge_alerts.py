"""Contract tests: monitor bridge endpoints expose only dispatched alerts."""
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient

from stock_monitor.live.api.app import create_app
from stock_monitor.live.models import Alert, Bar, QualityStatus

NOW = datetime(2026, 10, 29, 3, 0, tzinfo=timezone.utc)
BAR_END = datetime(2026, 10, 29, 2, 45, tzinfo=timezone.utc)


def _bar(symbol: str, bar_end: datetime, close: float) -> Bar:
    return Bar(
        symbol=symbol,
        bar_start_utc=bar_end - timedelta(minutes=5),
        bar_end_utc=bar_end,
        open=close - 0.2,
        high=close + 0.3,
        low=close - 0.4,
        close=close,
        volume=50000,
        is_complete=True,
        minute_status=(),
        quality_status=QualityStatus.OK,
        close_reason="watermark",
    )


def _alert(symbol: str, bar_end: datetime, suppressed: bool, score: float = 20.0) -> Alert:
    return Alert(
        alert_id=f"{symbol}_{int(bar_end.timestamp())}",
        symbol=symbol,
        bar_end_utc=bar_end,
        anomaly_score=score,
        threshold=11.0,
        anomaly_type="segment" if suppressed else "point",
        model_version="20261014_v2_frozen",
        quality_status=QualityStatus.OK,
        payload={
            "anomaly_score": score,
            "threshold": 11.0,
            "priority": "normal",
            "pct_change": 1.5,
            "volume_ratio": 2.4,
            "streak": 2,
        },
        created_at_utc=bar_end,
        suppressed=suppressed,
        suppressed_reason="cooldown_active" if suppressed else None,
    )


def _engine(bars_by_symbol, alerts, outbox=None) -> SimpleNamespace:
    metrics = SimpleNamespace(
        internal_latency_seconds=0.42,
        provider_lag_seconds=1.1,
        inference_ms=12.0,
        queue_depth=0,
        bars_closed_total=3,
        alerts_total=1,
    )
    scheduler = SimpleNamespace(
        phase_at=lambda ts=None: SimpleNamespace(value="CONTINUOUS"),
        is_continuous_session=lambda ts=None: True,
    )
    return SimpleNamespace(
        clock=SimpleNamespace(now_utc=lambda: NOW),
        recent_bars=bars_by_symbol,
        recent_alerts=alerts,
        metrics=metrics,
        scheduler=scheduler,
        mode=SimpleNamespace(value="live"),
        outbox=outbox,
    )


def _bars() -> dict:
    return {
        "FPT": [
            _bar("FPT", BAR_END - timedelta(minutes=10), 57.0),
            _bar("FPT", BAR_END - timedelta(minutes=5), 57.3),
            _bar("FPT", BAR_END, 57.8),
        ]
    }


def test_monitor_excludes_suppressed_alerts_and_reports_counts():
    alerts = [
        _alert("FPT", BAR_END - timedelta(minutes=15), suppressed=False),
        _alert("FPT", BAR_END - timedelta(minutes=10), suppressed=True),
        _alert("FPT", BAR_END, suppressed=True),
        # Outside the active bar window: must not surface as a ghost event.
        _alert("FPT", BAR_END - timedelta(days=1), suppressed=False),
    ]
    client = TestClient(create_app(engine=_engine(_bars(), alerts)))

    body = client.get("/api/monitor", params={"symbol": "FPT"}).json()

    assert [e["target_time"] for e in body["events"]] == [
        (BAR_END - timedelta(minutes=15)).isoformat()
    ]
    assert body["operator_status"]["alert_count"] == 1
    assert body["operator_status"]["suppressed_alerts"] == 2


def test_monitor_fallback_outbox_marks_suppressed_rows(tmp_path):
    db_path = tmp_path / "live.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE outbox (alert_id TEXT, symbol TEXT, bar_end_utc TEXT, "
        "status TEXT, payload_json TEXT)"
    )
    payload = '{"anomaly_score": 22.0, "threshold": 11.0, "anomaly_type": "segment"}'
    conn.execute(
        "INSERT INTO outbox VALUES (?, ?, ?, ?, ?)",
        ("a1", "FPT", (BAR_END - timedelta(minutes=5)).isoformat(), "sent", payload),
    )
    conn.execute(
        "INSERT INTO outbox VALUES (?, ?, ?, ?, ?)",
        ("a2", "FPT", BAR_END.isoformat(), "suppressed", payload),
    )
    conn.commit()
    conn.close()

    engine = _engine(_bars(), [], outbox=SimpleNamespace(db_path=str(db_path)))
    client = TestClient(create_app(engine=engine))

    body = client.get("/api/monitor", params={"symbol": "FPT"}).json()

    assert [e["target_time"] for e in body["events"]] == [
        (BAR_END - timedelta(minutes=5)).isoformat()
    ]
    assert body["operator_status"]["alert_count"] == 1
    assert body["operator_status"]["suppressed_alerts"] == 1


def test_overview_counts_only_dispatched_alerts():
    bars_by_symbol = _bars()
    bars_by_symbol["HPG"] = [_bar("HPG", BAR_END, 27.4)]
    alerts = [
        _alert("FPT", BAR_END - timedelta(minutes=15), suppressed=False),
        _alert("FPT", BAR_END - timedelta(minutes=5), suppressed=True),
        _alert("FPT", BAR_END, suppressed=True),
        _alert("HPG", BAR_END, suppressed=True),
    ]
    client = TestClient(create_app(engine=_engine(bars_by_symbol, alerts)))

    rows = {r["symbol"]: r for r in client.get("/api/monitor/overview").json()}

    fpt = rows["FPT"]
    assert fpt["alert_count"] == 1
    assert fpt["suppressed_count"] == 2
    assert fpt["status"] == "Cần rà soát"
    assert fpt["latest_alert"]["bar_end_utc"] == (
        BAR_END - timedelta(minutes=15)
    ).isoformat()

    hpg = rows["HPG"]
    assert hpg["alert_count"] == 0
    assert hpg["suppressed_count"] == 1
    assert hpg["status"] == "Bình thường"
    assert hpg["latest_alert"] is None
