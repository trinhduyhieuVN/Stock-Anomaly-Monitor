"""Alert notification dispatchers for Telegram, Webhooks, and console/file.

Implements:
1. Injected HttpClient Protocol for zero external network calls during tests.
2. Telegram notifier supporting HTML and MarkdownV2 with strict character escaping.
3. Webhook notifier for Discord / Slack / custom payloads.
4. Error taxonomy mapped to outbox retry policies (429 Retry-After, 400 Dead-Letter, 5xx Transient).
5. Graceful disabling when tokens/URLs are not provided.
"""
from __future__ import annotations

import html
import logging
import re
from typing import Any, Dict, Optional, Protocol, runtime_checkable
from zoneinfo import ZoneInfo

from stock_monitor.live.models import Alert
from stock_monitor.live.outbox import (
    PermanentDeliveryError,
    RateLimitDeliveryError,
    TransientDeliveryError,
)

logger = logging.getLogger(__name__)

VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

# Characters requiring escape in Telegram MarkdownV2
MARKDOWN_V2_SPECIAL_CHARS = re.compile(r"([_*\[\]()~`>#+\-=|{}.!\\])")


def escape_markdown_v2(text: str) -> str:
    """Escape Telegram MarkdownV2 special characters."""
    return MARKDOWN_V2_SPECIAL_CHARS.sub(r"\\\1", text)


@runtime_checkable
class HttpResponse(Protocol):
    status_code: int
    headers: Dict[str, str]
    text: str


class SimpleHttpResponse:
    def __init__(self, status_code: int, text: str = "", headers: Optional[Dict[str, str]] = None) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


@runtime_checkable
class HttpClient(Protocol):
    """Protocol for asynchronous HTTP clients."""
    async def post(
        self,
        url: str,
        json: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 10.0,
    ) -> HttpResponse:
        ...


class HttpxClient:
    """Production HttpClient implementation using httpx."""
    def __init__(self) -> None:
        import httpx  # Lazy import
        self._client = httpx.AsyncClient()

    async def post(
        self,
        url: str,
        json: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 10.0,
    ) -> HttpResponse:
        import httpx
        try:
            resp = await self._client.post(url, json=json, headers=headers, timeout=timeout)
            return SimpleHttpResponse(
                status_code=resp.status_code,
                text=resp.text,
                headers=dict(resp.headers),
            )
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            raise TransientDeliveryError(f"HTTP network error: {exc}") from exc
        except Exception as exc:
            raise TransientDeliveryError(f"HTTP request unexpected error: {exc}") from exc

    async def close(self) -> None:
        await self._client.aclose()


def format_alert_html(alert: Alert) -> str:
    """Format alert message in Telegram HTML format."""
    vn_time = alert.bar_end_utc.astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    utc_time = alert.bar_end_utc.strftime("%Y-%m-%d %H:%M:%S")

    payload = alert.payload
    close = payload.get("close", 0.0)
    pct = payload.get("pct_change", 0.0)
    vol = payload.get("volume", 0.0)
    vol_ref = payload.get("volume_reference")
    vol_ratio = payload.get("volume_ratio", 1.0)
    score = alert.anomaly_score
    thresh = alert.threshold
    anom_type = alert.anomaly_type
    model_ver = alert.model_version
    quality = alert.quality_status.value.upper()

    vol_text = f"{vol:,.0f}"
    if vol_ref:
        vol_text += f" ({vol_ratio:.2f}x so với trung vị {vol_ref:,.0f})"
    else:
        vol_text += f" ({vol_ratio:.2f}x)"

    sign = "+" if pct > 0 else ""

    return (
        f"🚨 <b>[{html.escape(alert.symbol)}] Phát hiện bất thường ({html.escape(anom_type)})</b>\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⏰ <b>Thời gian đóng nến:</b>\n"
        f"• VN: {vn_time}\n"
        f"• UTC: {utc_time}\n\n"
        f"📊 <b>Biến động giá & Khối lượng:</b>\n"
        f"• Giá đóng: {close:,.0f} ({sign}{pct:.2f}%)\n"
        f"• Khối lượng: {vol_text}\n\n"
        f"🎯 <b>Đánh giá mô hình:</b>\n"
        f"• Điểm dị biệt: {score:.4f} / Ngưỡng: {thresh:.4f}\n"
        f"• Model: <code>{html.escape(model_ver)}</code>\n"
        f"• Chất lượng dữ liệu: {quality}\n"
        f"• Alert ID: <code>{html.escape(alert.alert_id)}</code>\n\n"
        f"⚠️ <i>Cảnh báo hỗ trợ rà soát thống kê, không phải khuyến nghị đầu tư.</i>"
    )


def format_alert_markdown_v2(alert: Alert) -> str:
    """Format alert message in Telegram MarkdownV2 format."""
    vn_time = alert.bar_end_utc.astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    utc_time = alert.bar_end_utc.strftime("%Y-%m-%d %H:%M:%S")

    payload = alert.payload
    close = payload.get("close", 0.0)
    pct = payload.get("pct_change", 0.0)
    vol = payload.get("volume", 0.0)
    vol_ref = payload.get("volume_reference")
    vol_ratio = payload.get("volume_ratio", 1.0)
    score = alert.anomaly_score
    thresh = alert.threshold
    anom_type = alert.anomaly_type
    model_ver = alert.model_version
    quality = alert.quality_status.value.upper()

    vol_text = f"{vol:,.0f}"
    if vol_ref:
        vol_text += f" ({vol_ratio:.2f}x so với trung vị {vol_ref:,.0f})"
    else:
        vol_text += f" ({vol_ratio:.2f}x)"

    sign = "+" if pct > 0 else ""

    text = (
        f"🚨 *[{alert.symbol}] Phát hiện bất thường ({anom_type})*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"⏰ *Thời gian đóng nến:*\n"
        f"• VN: {vn_time}\n"
        f"• UTC: {utc_time}\n\n"
        f"📊 *Biến động giá & Khối lượng:*\n"
        f"• Giá đóng: {close:,.0f} ({sign}{pct:.2f}%)\n"
        f"• Khối lượng: {vol_text}\n\n"
        f"🎯 *Đánh giá mô hình:*\n"
        f"• Điểm dị biệt: {score:.4f} / Ngưỡng: {thresh:.4f}\n"
        f"• Model: `{model_ver}`\n"
        f"• Chất lượng dữ liệu: {quality}\n"
        f"• Alert ID: `{alert.alert_id}`\n\n"
        f"⚠️ _Cảnh báo hỗ trợ rà soát thống kê, không phải khuyến nghị đầu tư._"
    )
    return escape_markdown_v2(text)


def format_alert_plain(alert: Alert) -> str:
    """Format plain text alert message."""
    vn_time = alert.bar_end_utc.astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
    utc_time = alert.bar_end_utc.strftime("%Y-%m-%d %H:%M:%S")

    payload = alert.payload
    close = payload.get("close", 0.0)
    pct = payload.get("pct_change", 0.0)
    vol = payload.get("volume", 0.0)
    vol_ref = payload.get("volume_reference")
    vol_ratio = payload.get("volume_ratio", 1.0)
    sign = "+" if pct > 0 else ""

    vol_text = f"{vol:,.0f}"
    if vol_ref:
        vol_text += f" ({vol_ratio:.2f}x so với trung vị {vol_ref:,.0f})"

    return (
        f"[{alert.symbol}] Phát hiện bất thường ({alert.anomaly_type})\n"
        f"Thời gian: VN {vn_time} | UTC {utc_time}\n"
        f"Giá đóng: {close:,.0f} ({sign}{pct:.2f}%)\n"
        f"Khối lượng: {vol_text}\n"
        f"Điểm dị biệt: {alert.anomaly_score:.4f} / Ngưỡng: {alert.threshold:.4f}\n"
        f"Model: {alert.model_version} | Status: {alert.quality_status.value}\n"
        f"Alert ID: {alert.alert_id}\n"
        f"Cảnh báo hỗ trợ rà soát thống kê, không phải khuyến nghị đầu tư."
    )


class TelegramAlertNotifier:
    """Dispatches alerts to Telegram channel/chat with HTML parse mode."""

    def __init__(
        self,
        bot_token: Optional[str] = None,
        chat_id: Optional[str] = None,
        http_client: Optional[HttpClient] = None,
        parse_mode: str = "HTML",
    ) -> None:
        self.bot_token = bot_token
        self.chat_id = chat_id
        self.http_client = http_client or HttpxClient()
        self.parse_mode = parse_mode.upper()
        self._warned_disabled = False

        if not self.bot_token or not self.chat_id:
            self.enabled = False
            self._log_disabled_once()
        else:
            self.enabled = True

    def _log_disabled_once(self) -> None:
        if not self._warned_disabled:
            logger.warning(
                "TelegramAlertNotifier is disabled: STOCK_MONITOR_TELEGRAM_TOKEN or "
                "STOCK_MONITOR_TELEGRAM_CHAT_ID is missing. Alerts will not be sent to Telegram."
            )
            self._warned_disabled = True

    async def notify(self, alert: Alert) -> bool:
        """Send alert to Telegram. Raises appropriate Outbox delivery errors on failure."""
        if not self.enabled:
            self._log_disabled_once()
            return True  # Graceful bypass without throwing

        if self.parse_mode == "HTML":
            text = format_alert_html(alert)
        else:
            text = format_alert_markdown_v2(alert)

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": self.parse_mode,
            "disable_web_page_preview": True,
        }

        resp = await self.http_client.post(url, json=payload, timeout=10.0)

        if 200 <= resp.status_code < 300:
            return True

        if resp.status_code == 429:
            retry_after = 5.0
            header_val = resp.headers.get("retry-after") or resp.headers.get("Retry-After")
            if header_val:
                try:
                    retry_after = float(header_val)
                except ValueError:
                    pass
            raise RateLimitDeliveryError(
                f"Telegram 429 Too Many Requests: {resp.text}",
                retry_after_seconds=retry_after,
            )

        if resp.status_code in {400, 401, 403, 404}:
            raise PermanentDeliveryError(
                f"Telegram permanent client error HTTP {resp.status_code}: {resp.text}",
                status_code=resp.status_code,
            )

        # 5xx or unknown
        raise TransientDeliveryError(
            f"Telegram server error HTTP {resp.status_code}: {resp.text}",
            status_code=resp.status_code,
        )


class WebhookAlertNotifier:
    """Dispatches structured JSON payloads to webhooks (Discord, Slack, etc.)."""

    def __init__(
        self,
        webhook_url: Optional[str] = None,
        http_client: Optional[HttpClient] = None,
    ) -> None:
        self.webhook_url = webhook_url
        self.http_client = http_client or HttpxClient()
        self._warned_disabled = False

        if not self.webhook_url:
            self.enabled = False
            self._log_disabled_once()
        else:
            self.enabled = True

    def _log_disabled_once(self) -> None:
        if not self._warned_disabled:
            logger.warning(
                "WebhookAlertNotifier is disabled: webhook_url is missing. "
                "Alerts will not be sent to webhook."
            )
            self._warned_disabled = True

    async def notify(self, alert: Alert) -> bool:
        """Send alert to Webhook. Raises appropriate Outbox delivery errors on failure."""
        if not self.enabled or not self.webhook_url:
            self._log_disabled_once()
            return True

        plain_text = format_alert_plain(alert)
        vn_time = alert.bar_end_utc.astimezone(VN_TZ).strftime("%Y-%m-%d %H:%M:%S")
        payload_data = alert.payload
        close = payload_data.get("close", 0.0)
        pct = payload_data.get("pct_change", 0.0)
        vol = payload_data.get("volume", 0.0)

        # Slack and Discord compatible embed payload
        payload = {
            "text": plain_text,
            "content": f"🚨 **[{alert.symbol}]** Bất thường ({alert.anomaly_type}) lúc {vn_time}",
            "embeds": [
                {
                    "title": f"[{alert.symbol}] Phát hiện bất thường ({alert.anomaly_type})",
                    "description": f"Score: {alert.anomaly_score:.4f} (Ngưỡng: {alert.threshold:.4f})",
                    "fields": [
                        {"name": "Đóng cửa", "value": f"{close:,.0f} ({pct:+.2f}%)", "inline": True},
                        {"name": "Khối lượng", "value": f"{vol:,.0f}", "inline": True},
                        {"name": "Thời gian (VN)", "value": vn_time, "inline": True},
                        {"name": "Alert ID", "value": alert.alert_id, "inline": True},
                    ],
                    "footer": {
                        "text": "Cảnh báo hỗ trợ rà soát thống kê, không phải khuyến nghị đầu tư."
                    },
                }
            ],
        }

        resp = await self.http_client.post(self.webhook_url, json=payload, timeout=10.0)

        if 200 <= resp.status_code < 300:
            return True

        if resp.status_code == 429:
            retry_after = 5.0
            header_val = resp.headers.get("retry-after") or resp.headers.get("Retry-After")
            if header_val:
                try:
                    retry_after = float(header_val)
                except ValueError:
                    pass
            raise RateLimitDeliveryError(
                f"Webhook 429 Too Many Requests: {resp.text}",
                retry_after_seconds=retry_after,
            )

        if resp.status_code in {400, 401, 403, 404}:
            raise PermanentDeliveryError(
                f"Webhook permanent client error HTTP {resp.status_code}: {resp.text}",
                status_code=resp.status_code,
            )

        raise TransientDeliveryError(
            f"Webhook server error HTTP {resp.status_code}: {resp.text}",
            status_code=resp.status_code,
        )
