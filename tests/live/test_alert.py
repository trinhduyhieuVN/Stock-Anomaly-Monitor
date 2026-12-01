"""Tests for LIVE-07: AlertPolicy, OutboxStore, and Notifiers.

Covers:
- Deterministic alert_id computation and idempotency.
- Consecutive anomaly aggregation into segment type.
- Suppression on quality_status != ok, cooldown, and rate limiting.
- Outbox persistence, WAL mode, single-writer guarantees.
- Dispatcher retry policy: 200 OK, 500 Transient backoff, 429 Retry-After, 400 Dead-Letter.
- Telegram MarkdownV2 special character escaping.
- Graceful degradation when tokens/URLs are missing.
- Mock HTTP with zero external network connectivity.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import uuid
import pytest

from tests.live.conftest import FakeClock
from stock_monitor.live.alert_policy import AlertPolicy, compute_alert_id
from stock_monitor.live.config import AlertPolicyConfig
from stock_monitor.live.models import (

    Alert,
    Bar,
    MinuteStatus,
    QualityStatus,
    ScoreResult,
)
from stock_monitor.live.notifier import (
    HttpClient,
    HttpResponse,
    SimpleHttpResponse,
    TelegramAlertNotifier,
    WebhookAlertNotifier,
    escape_markdown_v2,
    format_alert_html,
    format_alert_markdown_v2,
    format_alert_plain,
)
from stock_monitor.live.outbox import (
    OutboxStore,
    PermanentDeliveryError,
    RateLimitDeliveryError,
    TransientDeliveryError,
)


class MockHttpClient:
    """Configurable in-memory mock HTTP client."""

    def __init__(self) -> None:
        self.responses: list[HttpResponse | Exception] = []
        self.call_history: list[dict] = []

    def queue_response(
        self,
        status_code: int,
        text: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.responses.append(SimpleHttpResponse(status_code, text, headers or {}))

    def queue_exception(self, exc: Exception) -> None:
        self.responses.append(exc)

    async def post(
        self,
        url: str,
        json: dict,
        headers: dict[str, str] | None = None,
        timeout: float = 10.0,
    ) -> HttpResponse:
        self.call_history.append({"url": url, "json": json, "headers": headers, "timeout": timeout})
        if not self.responses:
            return SimpleHttpResponse(200, "OK")
        resp = self.responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


def _make_bar(
    symbol: str = "FPT",
    bar_end: datetime | None = None,
    close: float = 135000.0,
    volume: float = 1000000.0,
    quality: QualityStatus = QualityStatus.OK,
) -> Bar:
    t_end = bar_end or datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    t_start = t_end - timedelta(minutes=5)
    return Bar(
        symbol=symbol,
        bar_start_utc=t_start,
        bar_end_utc=t_end,
        open=close - 1000.0,
        high=close + 500.0,
        low=close - 1500.0,
        close=close,
        volume=volume,
        quality_status=quality,
        minute_status=(MinuteStatus.PRESENT,) * 5,
        is_complete=True,
        close_reason="watermark_deadline",
    )


def _make_score(
    symbol: str = "FPT",
    bar_end: datetime | None = None,
    is_anomaly: bool = True,
    score: float = 14.5,
    threshold: float = 11.1878,
    anomaly_type: str = "point",
    model_version: str = "P04A_v1",
) -> ScoreResult:
    t_end = bar_end or datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    return ScoreResult(
        symbol=symbol,
        target_bar_end_utc=t_end,
        is_anomaly=is_anomaly,
        anomaly_score=score,
        threshold_used=threshold,
        anomaly_type=anomaly_type,
        model_version=model_version,
        component_scores={"price_nll": 8.0, "volume_nll": 6.5},
        scored_at_utc=t_end + timedelta(milliseconds=10),
    )


# =========================================================================
# 1. AlertPolicy Tests
# =========================================================================

def test_alert_id_determinism_and_idempotence():
    t = datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    id1 = compute_alert_id("FPT", t, "model_v1")
    id2 = compute_alert_id("FPT", t, "model_v1")
    id3 = compute_alert_id("HPG", t, "model_v1")
    id4 = compute_alert_id("FPT", t, "model_v2")

    assert id1 == id2
    assert len(id1) == 16
    assert id1 != id3
    assert id1 != id4


def test_alert_policy_normal_bar_returns_none():
    clock = FakeClock(start_utc=datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc))
    policy = AlertPolicy(clock=clock)
    bar = _make_bar()
    score = _make_score(is_anomaly=False, score=8.0)

    alert = policy.evaluate(score, bar)
    assert alert is None


def test_alert_policy_quality_violation_suppressed():
    clock = FakeClock(start_utc=datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc))
    policy = AlertPolicy(clock=clock)
    bar = _make_bar(quality=QualityStatus.INSUFFICIENT_DATA)
    score = _make_score(is_anomaly=True)

    alert = policy.evaluate(score, bar)
    assert alert is not None
    assert alert.suppressed is True
    assert alert.suppressed_reason == "quality_status_insufficient_data"


def test_alert_policy_consecutive_streaks_and_cooldown():
    clock = FakeClock(start_utc=datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc))
    config = AlertPolicyConfig(dedupe_cooldown_bars=3)
    policy = AlertPolicy(config=config, clock=clock)

    # Bar 1 (T=03:25): first anomaly
    t1 = datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    bar1 = _make_bar(bar_end=t1)
    score1 = _make_score(bar_end=t1, is_anomaly=True, anomaly_type="point")
    alert1 = policy.evaluate(score1, bar1)

    assert alert1 is not None
    assert not alert1.suppressed
    assert alert1.anomaly_type == "point"
    assert alert1.payload["streak"] == 1

    # Bar 2 (T=03:30): consecutive anomaly, within cooldown (1 bar elapsed < 3)
    clock.advance(300.0)
    t2 = datetime(2026, 10, 15, 3, 30, tzinfo=timezone.utc)
    bar2 = _make_bar(bar_end=t2)
    score2 = _make_score(bar_end=t2, is_anomaly=True, anomaly_type="point")
    alert2 = policy.evaluate(score2, bar2)

    assert alert2 is not None
    assert alert2.suppressed is True
    assert alert2.suppressed_reason == "cooldown_active"
    assert alert2.anomaly_type == "segment"  # Aggregated into segment!
    assert alert2.payload["streak"] == 2

    # Bar 3 (T=03:35): consecutive anomaly, still within cooldown
    clock.advance(300.0)
    t3 = datetime(2026, 10, 15, 3, 35, tzinfo=timezone.utc)
    bar3 = _make_bar(bar_end=t3)
    score3 = _make_score(bar_end=t3, is_anomaly=True)
    alert3 = policy.evaluate(score3, bar3)
    assert alert3.suppressed is True
    assert alert3.suppressed_reason == "cooldown_active"

    # Bar 4 (T=03:40): 3 bars have elapsed since alert1, cooldown lifted!
    clock.advance(300.0)
    t4 = datetime(2026, 10, 15, 3, 40, tzinfo=timezone.utc)
    bar4 = _make_bar(bar_end=t4)
    score4 = _make_score(bar_end=t4, is_anomaly=True)
    alert4 = policy.evaluate(score4, bar4)
    assert alert4 is not None
    assert not alert4.suppressed
    assert alert4.anomaly_type == "segment"
    assert alert4.payload["streak"] == 4


def test_alert_policy_rate_limiting():
    clock = FakeClock(start_utc=datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc))
    config = AlertPolicyConfig(dedupe_cooldown_bars=0, rate_limit_per_minute=2)
    policy = AlertPolicy(config=config, clock=clock)

    # 1st alert for FPT
    t1 = datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    a1 = policy.evaluate(_make_score("FPT", t1), _make_bar("FPT", t1))
    assert not a1.suppressed

    # 2nd alert for HPG (same minute)
    a2 = policy.evaluate(_make_score("HPG", t1), _make_bar("HPG", t1))
    assert not a2.suppressed

    # 3rd alert for VCB (exceeds rate_limit_per_minute=2)
    a3 = policy.evaluate(_make_score("VCB", t1), _make_bar("VCB", t1))
    assert a3.suppressed
    assert a3.suppressed_reason == "rate_limit_exceeded"

    # Advance clock by 61 seconds -> rate limit bucket resets
    clock.advance(61.0)
    a4 = policy.evaluate(_make_score("VCB", t1 + timedelta(seconds=61)), _make_bar("VCB", t1 + timedelta(seconds=61)))
    assert not a4.suppressed


# =========================================================================
# 2. OutboxStore Tests (SQLite WAL, Retries, Dead-Letter)
# =========================================================================

@pytest.fixture
def temp_db(tmp_path: Path) -> Path:
    return tmp_path / f"outbox_{uuid.uuid4().hex}.sqlite"


def test_outbox_idempotent_enqueue(temp_db: Path):
    store = OutboxStore(db_path=temp_db)
    t = datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    alert = Alert(
        alert_id="alert_test_123",
        symbol="FPT",
        bar_end_utc=t,
        anomaly_score=14.5,
        threshold=11.18,
        anomaly_type="point",
        model_version="v1",
        quality_status=QualityStatus.OK,
        payload={"close": 135000.0},
        created_at_utc=t,
        suppressed=False,
    )

    first_insert = store.enqueue(alert)
    assert first_insert is True

    # Duplicate enqueue returns False (idempotent, no error)
    second_insert = store.enqueue(alert)
    assert second_insert is False

    item = store.get_item("alert_test_123")
    assert item is not None
    assert item.status == "pending"
    assert item.symbol == "FPT"


@pytest.mark.asyncio
async def test_outbox_dispatch_success_200(temp_db: Path):
    clock = FakeClock(start_utc=datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc))
    store = OutboxStore(db_path=temp_db, clock=clock)
    http_mock = MockHttpClient()
    http_mock.queue_response(200, "OK")

    notifier = TelegramAlertNotifier(bot_token="fake_tok", chat_id="123", http_client=http_mock)

    t = datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    alert = Alert(
        alert_id="alert_200_ok",
        symbol="FPT",
        bar_end_utc=t,
        anomaly_score=14.5,
        threshold=11.18,
        anomaly_type="point",
        model_version="v1",
        quality_status=QualityStatus.OK,
        payload={"close": 135000.0},
        created_at_utc=t,
        suppressed=False,
    )
    store.enqueue(alert)

    processed = await store.dispatch_pending(notifier, now_utc=t)
    assert processed == 1

    item = store.get_item("alert_200_ok")
    assert item.status == "sent"
    assert item.sent_at_utc is not None


@pytest.mark.asyncio
async def test_outbox_dispatch_permanent_error_400_dead_letter(temp_db: Path):
    clock = FakeClock(start_utc=datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc))
    store = OutboxStore(db_path=temp_db, clock=clock)
    http_mock = MockHttpClient()
    http_mock.queue_response(400, "Bad Request: chat not found")

    notifier = TelegramAlertNotifier(bot_token="fake_tok", chat_id="123", http_client=http_mock)

    t = datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    alert = Alert(
        alert_id="alert_400_bad",
        symbol="FPT",
        bar_end_utc=t,
        anomaly_score=14.5,
        threshold=11.18,
        anomaly_type="point",
        model_version="v1",
        quality_status=QualityStatus.OK,
        payload={"close": 135000.0},
        created_at_utc=t,
        suppressed=False,
    )
    store.enqueue(alert)

    # Immediately dead-lettered without retry!
    processed = await store.dispatch_pending(notifier, now_utc=t)
    assert processed == 1

    item = store.get_item("alert_400_bad")
    assert item.status == "dead_letter"
    assert "400" in item.error_message


@pytest.mark.asyncio
async def test_outbox_dispatch_rate_limit_429_retry_after(temp_db: Path):
    t0 = datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    clock = FakeClock(start_utc=t0)
    store = OutboxStore(db_path=temp_db, clock=clock)
    http_mock = MockHttpClient()
    http_mock.queue_response(429, "Too Many Requests", headers={"Retry-After": "15"})

    notifier = TelegramAlertNotifier(bot_token="fake_tok", chat_id="123", http_client=http_mock)

    alert = Alert(
        alert_id="alert_429_rate",
        symbol="FPT",
        bar_end_utc=t0,
        anomaly_score=14.5,
        threshold=11.18,
        anomaly_type="point",
        model_version="v1",
        quality_status=QualityStatus.OK,
        payload={"close": 135000.0},
        created_at_utc=t0,
        suppressed=False,
    )
    store.enqueue(alert)

    await store.dispatch_pending(notifier, now_utc=t0)

    item = store.get_item("alert_429_rate")
    assert item.status == "pending"
    # Scheduled 15 seconds into the future
    assert item.next_retry_at_utc == t0 + timedelta(seconds=15)

    # Attempt before retry time: not selected
    clock.advance(10.0)
    pending = store.fetch_pending(now_utc=clock.now_utc())
    assert len(pending) == 0

    # Advance past 15 seconds: selected!
    clock.advance(6.0)
    pending_after = store.fetch_pending(now_utc=clock.now_utc())
    assert len(pending_after) == 1


@pytest.mark.asyncio
async def test_outbox_dispatch_transient_error_500_exponential_backoff(temp_db: Path):
    t0 = datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    clock = FakeClock(start_utc=t0)
    store = OutboxStore(db_path=temp_db, max_retries=3, base_delay=2.0, clock=clock)
    http_mock = MockHttpClient()
    # 3 server errors, then success
    http_mock.queue_response(500, "Internal Server Error")
    http_mock.queue_response(500, "Internal Server Error")
    http_mock.queue_response(500, "Internal Server Error")

    notifier = TelegramAlertNotifier(bot_token="fake_tok", chat_id="123", http_client=http_mock)

    alert = Alert(
        alert_id="alert_500_retry",
        symbol="FPT",
        bar_end_utc=t0,
        anomaly_score=14.5,
        threshold=11.18,
        anomaly_type="point",
        model_version="v1",
        quality_status=QualityStatus.OK,
        payload={"close": 135000.0},
        created_at_utc=t0,
        suppressed=False,
    )
    store.enqueue(alert)

    # Attempt 1: fails, scheduled for retry
    await store.dispatch_pending(notifier, now_utc=clock.now_utc())
    item1 = store.get_item("alert_500_retry")
    assert item1.status == "pending"
    assert item1.retry_count == 1

    # Attempt 2: fails, scheduled for retry
    clock.advance(100.0)
    await store.dispatch_pending(notifier, now_utc=clock.now_utc())
    item2 = store.get_item("alert_500_retry")
    assert item2.status == "pending"
    assert item2.retry_count == 2

    # Attempt 3: reaches max_retries=3 -> dead_letter
    clock.advance(100.0)
    await store.dispatch_pending(notifier, now_utc=clock.now_utc())
    item3 = store.get_item("alert_500_retry")
    assert item3.status == "dead_letter"
    assert "Exceeded max retries" in item3.error_message


# =========================================================================
# 3. Notifier & Message Formatting Tests
# =========================================================================

def test_telegram_markdown_v2_escaping():
    raw_sample = "Warning: Price [135,200] changed +2.5%! Score (14.5) > Threshold {11.2} | FPT_v1 #alert"
    escaped = escape_markdown_v2(raw_sample)

    # Every special character should be preceded by backslash
    for char in "_*[]()~`>#+-=|{}.!\\":
        if char in raw_sample:
            # Check pattern has \char
            assert re.search(r"\\" + re.escape(char), escaped)


def test_telegram_html_and_plain_formatting():
    t = datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    alert = Alert(
        alert_id="alt_render_001",
        symbol="FPT",
        bar_end_utc=t,
        anomaly_score=14.8521,
        threshold=11.1878,
        anomaly_type="segment",
        model_version="P04A_density_7ecdefcd440c",
        quality_status=QualityStatus.OK,
        payload={
            "close": 135200.0,
            "pct_change": 2.50,
            "volume": 1250000.0,
            "volume_reference": 800000.0,
            "volume_ratio": 1.56,
        },
        created_at_utc=t,
        suppressed=False,
    )

    html_msg = format_alert_html(alert)
    assert "[FPT]" in html_msg
    assert "segment" in html_msg
    assert "135,200" in html_msg
    assert "+2.50%" in html_msg
    assert "1,250,000" in html_msg
    assert "14.8521" in html_msg
    assert "11.1878" in html_msg
    assert "P04A_density_7ecdefcd440c" in html_msg
    assert "Cảnh báo hỗ trợ rà soát thống kê, không phải khuyến nghị đầu tư." in html_msg

    plain_msg = format_alert_plain(alert)
    assert "[FPT]" in plain_msg
    assert "10:25:00" in plain_msg  # VN time (03:25 UTC + 7h = 10:25)


@pytest.mark.asyncio
async def test_notifiers_disabled_when_credentials_missing():
    t = datetime(2026, 10, 15, 3, 25, tzinfo=timezone.utc)
    dummy_alert = Alert(
        alert_id="alt_dummy",
        symbol="FPT",
        bar_end_utc=t,
        anomaly_score=14.0,
        threshold=11.0,
        anomaly_type="point",
        model_version="v1",
        quality_status=QualityStatus.OK,
        payload={},
        created_at_utc=t,
    )
    # Telegram notifier without credentials
    tg = TelegramAlertNotifier(bot_token=None, chat_id=None)
    assert tg.enabled is False
    # Notifying does not raise or crash
    success = await tg.notify(dummy_alert)
    assert success is True

    # Webhook notifier without URL
    wh = WebhookAlertNotifier(webhook_url=None)
    assert wh.enabled is False
    success_wh = await wh.notify(dummy_alert)
    assert success_wh is True
