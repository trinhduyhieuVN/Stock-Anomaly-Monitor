"""Tests verifying immutability, UTC enforcement, and model validation."""
from dataclasses import FrozenInstanceError
from datetime import datetime, timezone
import pytest

from stock_monitor.live.models import (
    Alert,
    Bar,
    BarClosedEvent,
    MinuteStatus,
    QualityStatus,
    RawEvent,
    ScoreResult,
)


def test_raw_event_immutability_and_utc():
    now = datetime(2026, 10, 14, 9, 20, 0, tzinfo=timezone.utc)
    event = RawEvent(
        seq=1,
        symbol="FPT",
        event_time_utc=now,
        recv_time_utc=now,
        payload={"price": 100000, "volume": 500},
    )
    with pytest.raises(FrozenInstanceError):
        event.seq = 2  # type: ignore

    # Naive timestamp must be rejected
    naive = datetime(2026, 10, 14, 9, 20, 0)
    with pytest.raises(ValueError, match="must explicitly have timezone.utc"):
        RawEvent(seq=1, symbol="FPT", event_time_utc=naive, recv_time_utc=now, payload={})


def test_bar_validation_rules():
    t_start = datetime(2026, 10, 14, 9, 15, 0, tzinfo=timezone.utc)
    t_end = datetime(2026, 10, 14, 9, 20, 0, tzinfo=timezone.utc)

    # Valid bar
    bar = Bar(
        symbol="HPG",
        bar_start_utc=t_start,
        bar_end_utc=t_end,
        open=25000.0,
        high=25500.0,
        low=24900.0,
        close=25200.0,
        volume=12000,
        is_complete=True,
        minute_status=(MinuteStatus.PRESENT,) * 5,
        quality_status=QualityStatus.OK,
        close_reason="watermark",
    )
    assert bar.symbol == "HPG"
    assert bar.quality_status == QualityStatus.OK
    with pytest.raises(FrozenInstanceError):
        bar.open = 26000.0  # type: ignore

    # Invalid OHLC ordering
    with pytest.raises(ValueError, match="Invalid OHLC ordering"):
        Bar(
            symbol="HPG",
            bar_start_utc=t_start,
            bar_end_utc=t_end,
            open=25000.0,
            high=24000.0,  # high < open
            low=23000.0,
            close=23500.0,
            volume=1000,
            is_complete=True,
            minute_status=(MinuteStatus.PRESENT,) * 5,
            quality_status=QualityStatus.OK,
            close_reason="watermark",
        )

    # Non-positive price
    with pytest.raises(ValueError, match="Prices must be positive"):
        Bar(
            symbol="HPG",
            bar_start_utc=t_start,
            bar_end_utc=t_end,
            open=0.0,
            high=10.0,
            low=0.0,
            close=5.0,
            volume=100,
            is_complete=True,
            minute_status=(MinuteStatus.PRESENT,) * 5,
            quality_status=QualityStatus.OK,
            close_reason="watermark",
        )


def test_score_result_and_alert_utc():
    t_end = datetime(2026, 10, 14, 9, 20, 0, tzinfo=timezone.utc)
    score = ScoreResult(
        symbol="VCB",
        target_bar_end_utc=t_end,
        is_anomaly=True,
        anomaly_score=14.5,
        threshold_used=10.569,
        anomaly_type="point",
        model_version="density_v1",
        component_scores={"nll": 14.5},
        scored_at_utc=t_end,
    )
    assert score.is_anomaly is True

    alert = Alert(
        alert_id="test_alert_123",
        symbol="VCB",
        bar_end_utc=t_end,
        anomaly_score=14.5,
        threshold=10.569,
        anomaly_type="point",
        model_version="density_v1",
        quality_status=QualityStatus.OK,
        payload={"score": 14.5},
        created_at_utc=t_end,
    )
    assert alert.alert_id == "test_alert_123"
    assert alert.suppressed is False
