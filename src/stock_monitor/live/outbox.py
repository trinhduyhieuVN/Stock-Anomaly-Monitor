"""Outbox pattern implementation using SQLite WAL mode.

Guarantees:
- Inference path never blocks on external notification delivery.
- Enqueue is atomic and idempotent via SQLite PRIMARY KEY.
- Dispatcher worker handles retries with exponential backoff, jitter, and 429 Retry-After.
- Permanent delivery errors (e.g., HTTP 400) immediately move to dead-letter.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import random
import sqlite3
from typing import Any, Dict, List, Optional

from stock_monitor.live.interfaces import AlertNotifier, Clock, SystemClock
from stock_monitor.live.models import Alert, QualityStatus


class PermanentDeliveryError(Exception):
    """Errors that should never be retried (e.g., HTTP 400, 401, 403)."""
    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class RateLimitDeliveryError(Exception):
    """HTTP 429 Too Many Requests with optional Retry-After header."""
    def __init__(self, message: str, retry_after_seconds: float = 5.0) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class TransientDeliveryError(Exception):
    """Temporary failures (e.g., timeout, 500, 502, 503, connection dropped)."""
    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class OutboxItem:
    alert_id: str
    symbol: str
    bar_end_utc: datetime
    created_at_utc: datetime
    payload: Dict[str, Any]
    status: str  # 'pending', 'sent', 'dead_letter', 'suppressed'
    retry_count: int
    next_retry_at_utc: datetime
    error_message: Optional[str] = None
    sent_at_utc: Optional[datetime] = None

    def to_alert(self) -> Alert:
        quality_str = self.payload.get("quality_status", "ok")
        try:
            quality = QualityStatus(quality_str)
        except ValueError:
            quality = QualityStatus.OK

        return Alert(
            alert_id=self.alert_id,
            symbol=self.symbol,
            bar_end_utc=self.bar_end_utc,
            anomaly_score=float(self.payload.get("anomaly_score", 0.0)),
            threshold=float(self.payload.get("threshold", 0.0)),
            anomaly_type=str(self.payload.get("anomaly_type", "point")),
            model_version=str(self.payload.get("model_version", "unknown")),
            quality_status=quality,
            payload=self.payload,
            created_at_utc=self.created_at_utc,
            suppressed=(self.status == "suppressed"),
            suppressed_reason=self.error_message if self.status == "suppressed" else None,
        )


class OutboxStore:
    """SQLite WAL single-writer store for managing alert outbox and dispatch status."""

    def __init__(
        self,
        db_path: str | Path,
        max_retries: int = 5,
        base_delay: float = 1.0,
        max_delay: float = 60.0,
        clock: Optional[Clock] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.max_retries = max_retries
        self.base_delay = base_delay
        self.max_delay = max_delay
        self.clock = clock or SystemClock()

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def _init_db(self) -> None:
        with self._get_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS outbox (
                    alert_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    bar_end_utc TEXT NOT NULL,
                    created_at_utc TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    next_retry_at_utc TEXT NOT NULL,
                    error_message TEXT,
                    sent_at_utc TEXT
                );
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_outbox_pending
                ON outbox(status, next_retry_at_utc);
            """)

    def enqueue(self, alert: Alert) -> bool:
        """Enqueue alert into SQLite. Idempotent: returns True if inserted, False if duplicate."""
        now_utc = self.clock.now_utc()
        now_iso = now_utc.astimezone(timezone.utc).isoformat()
        bar_end_iso = alert.bar_end_utc.astimezone(timezone.utc).isoformat()

        status = "suppressed" if alert.suppressed else "pending"
        err_msg = alert.suppressed_reason if alert.suppressed else None

        # Include model_version and quality_status in payload if missing
        payload = dict(alert.payload)
        payload.setdefault("model_version", alert.model_version)
        payload.setdefault("quality_status", alert.quality_status.value)
        payload.setdefault("anomaly_score", alert.anomaly_score)
        payload.setdefault("threshold", alert.threshold)
        payload.setdefault("anomaly_type", alert.anomaly_type)

        payload_json = json.dumps(payload, ensure_ascii=False)

        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("""
                INSERT OR IGNORE INTO outbox (
                    alert_id, symbol, bar_end_utc, created_at_utc,
                    payload_json, status, retry_count, next_retry_at_utc,
                    error_message, sent_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, NULL);
            """, (
                alert.alert_id,
                alert.symbol,
                bar_end_iso,
                now_iso,
                payload_json,
                status,
                now_iso,
                err_msg,
            ))
            return cur.rowcount > 0

    def fetch_pending(self, now_utc: Optional[datetime] = None, limit: int = 50) -> List[OutboxItem]:
        """Fetch pending alerts ready for delivery (next_retry_at_utc <= now)."""
        now = (now_utc or self.clock.now_utc()).astimezone(timezone.utc).isoformat()
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT alert_id, symbol, bar_end_utc, created_at_utc,
                       payload_json, status, retry_count, next_retry_at_utc,
                       error_message, sent_at_utc
                FROM outbox
                WHERE status = 'pending' AND next_retry_at_utc <= ?
                ORDER BY created_at_utc ASC
                LIMIT ?;
            """, (now, limit))
            rows = cur.fetchall()

        items: List[OutboxItem] = []
        for r in rows:
            items.append(OutboxItem(
                alert_id=r["alert_id"],
                symbol=r["symbol"],
                bar_end_utc=datetime.fromisoformat(r["bar_end_utc"]),
                created_at_utc=datetime.fromisoformat(r["created_at_utc"]),
                payload=json.loads(r["payload_json"]),
                status=r["status"],
                retry_count=int(r["retry_count"]),
                next_retry_at_utc=datetime.fromisoformat(r["next_retry_at_utc"]),
                error_message=r["error_message"],
                sent_at_utc=datetime.fromisoformat(r["sent_at_utc"]) if r["sent_at_utc"] else None,
            ))
        return items

    def mark_sent(self, alert_id: str, sent_at_utc: Optional[datetime] = None) -> None:
        """Mark an alert as successfully delivered."""
        now = (sent_at_utc or self.clock.now_utc()).astimezone(timezone.utc).isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE outbox
                SET status = 'sent', sent_at_utc = ?, error_message = NULL
                WHERE alert_id = ?;
            """, (now, alert_id))

    def mark_dead_letter(self, alert_id: str, error_message: str) -> None:
        """Move an alert to dead_letter status (permanent failure or max retries)."""
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE outbox
                SET status = 'dead_letter', error_message = ?
                WHERE alert_id = ?;
            """, (error_message, alert_id))

    def mark_retry(
        self,
        alert_id: str,
        error_message: str,
        next_retry_at_utc: datetime,
        new_retry_count: int,
    ) -> None:
        """Schedule alert for future retry with updated backoff."""
        next_iso = next_retry_at_utc.astimezone(timezone.utc).isoformat()
        with self._get_connection() as conn:
            conn.execute("""
                UPDATE outbox
                SET retry_count = ?, next_retry_at_utc = ?, error_message = ?
                WHERE alert_id = ?;
            """, (new_retry_count, next_iso, error_message, alert_id))

    def get_item(self, alert_id: str) -> Optional[OutboxItem]:
        """Retrieve single outbox item by alert_id."""
        with self._get_connection() as conn:
            cur = conn.cursor()
            cur.execute("""
                SELECT alert_id, symbol, bar_end_utc, created_at_utc,
                       payload_json, status, retry_count, next_retry_at_utc,
                       error_message, sent_at_utc
                FROM outbox
                WHERE alert_id = ?;
            """, (alert_id,))
            r = cur.fetchone()
            if r is None:
                return None
            return OutboxItem(
                alert_id=r["alert_id"],
                symbol=r["symbol"],
                bar_end_utc=datetime.fromisoformat(r["bar_end_utc"]),
                created_at_utc=datetime.fromisoformat(r["created_at_utc"]),
                payload=json.loads(r["payload_json"]),
                status=r["status"],
                retry_count=int(r["retry_count"]),
                next_retry_at_utc=datetime.fromisoformat(r["next_retry_at_utc"]),
                error_message=r["error_message"],
                sent_at_utc=datetime.fromisoformat(r["sent_at_utc"]) if r["sent_at_utc"] else None,
            )

    async def dispatch_pending(
        self,
        notifier: AlertNotifier,
        now_utc: Optional[datetime] = None,
        limit: int = 50,
    ) -> int:
        """Process pending outbox items and dispatch through notifier.

        Handles:
        - 200 OK -> mark_sent
        - PermanentDeliveryError (400, 401, 403) -> mark_dead_letter
        - RateLimitDeliveryError (429) -> respect retry_after
        - TransientDeliveryError (timeout, 500) -> backoff retry or dead-letter if max retries
        """
        now = now_utc or self.clock.now_utc()
        pending = self.fetch_pending(now_utc=now, limit=limit)
        processed_count = 0

        for item in pending:
            alert = item.to_alert()
            try:
                success = await notifier.notify(alert)
                if success:
                    self.mark_sent(alert.alert_id, self.clock.now_utc())
                    processed_count += 1
                else:
                    # Generic failure treated as transient
                    self._handle_transient_failure(item, "Notifier returned False", now)
            except PermanentDeliveryError as exc:
                self.mark_dead_letter(alert.alert_id, str(exc))
                processed_count += 1
            except RateLimitDeliveryError as exc:
                next_retry = now + timedelta(seconds=exc.retry_after_seconds)
                self.mark_retry(alert.alert_id, str(exc), next_retry, item.retry_count)
                processed_count += 1
            except Exception as exc:
                self._handle_transient_failure(item, str(exc), now)
                processed_count += 1

        return processed_count

    def _handle_transient_failure(self, item: OutboxItem, error_msg: str, now: datetime) -> None:
        new_retry = item.retry_count + 1
        if new_retry >= self.max_retries:
            self.mark_dead_letter(
                item.alert_id,
                f"Exceeded max retries ({self.max_retries}): {error_msg}",
            )
        else:
            # Exponential backoff with jitter
            backoff = min(self.max_delay, self.base_delay * (2 ** new_retry))
            jitter = random.uniform(0.0, backoff * 0.1)
            next_retry = now + timedelta(seconds=(backoff + jitter))
            self.mark_retry(item.alert_id, error_msg, next_retry, new_retry)
