"""Review store and labeling queue with SQLite WAL append-only and trigger protection.

Ensures strict audit compliance:
- UPDATE and DELETE are blocked by SQLite triggers on the `labels` table.
- Label editing inserts a new record; latest record by timestamp is effective.
- Labeling queue supports blind mode, mixed sampling of alerts and non-alerts,
  and dual-reviewer assignment for Cohen's kappa measurement.
"""

from __future__ import annotations

import csv
import json
import logging
import random
import sqlite3
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, Union

logger = logging.getLogger(__name__)

VALID_LABELS = {"noteworthy", "ordinary", "uncertain", "data_error"}


@dataclass(frozen=True)
class LabelRecord:
    label_id: str
    item_id: str
    item_type: str
    symbol: str
    bar_end_utc: str
    label: str
    reviewer_id: str
    ts_utc: str
    comment: str
    blind_mode: bool
    model_version: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class QueueItem:
    queue_id: str
    item_id: str
    item_type: str
    symbol: str
    bar_end_utc: str
    is_alert: bool
    score: Optional[float]
    threshold: Optional[float]
    quality_status: str
    assigned_reviewers: List[str]
    status: str
    created_at_utc: str

    def to_dict(self, blind: bool = True) -> Dict[str, Any]:
        d = asdict(self)
        if blind:
            d["is_alert"] = None
            d["score"] = None
            d["threshold"] = None
        return d


class ReviewStore:
    """Append-only audit store for review labels and calibration queues."""

    def __init__(self, db_path: Union[str, Path] = ".local/live/review_journal.sqlite") -> None:
        self.db_path = Path(db_path)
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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS labels (
                    label_id TEXT PRIMARY KEY,
                    item_id TEXT NOT NULL,
                    item_type TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    bar_end_utc TEXT NOT NULL,
                    label TEXT NOT NULL,
                    reviewer_id TEXT NOT NULL,
                    ts_utc TEXT NOT NULL,
                    comment TEXT DEFAULT '',
                    blind_mode INTEGER NOT NULL DEFAULT 1,
                    model_version TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_labels_item
                ON labels (item_id, reviewer_id, ts_utc);
                """
            )
            # Create triggers to block UPDATE and DELETE
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS prevent_label_update
                BEFORE UPDATE ON labels
                BEGIN
                    SELECT RAISE(ABORT, 'Audit violation: UPDATE is prohibited on labels table');
                END;
                """
            )
            conn.execute(
                """
                CREATE TRIGGER IF NOT EXISTS prevent_label_delete
                BEFORE DELETE ON labels
                BEGIN
                    SELECT RAISE(ABORT, 'Audit violation: DELETE is prohibited on labels table');
                END;
                """
            )

            # Table for labeling queue
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS labeling_queue (
                    queue_id TEXT PRIMARY KEY,
                    item_id TEXT NOT NULL UNIQUE,
                    item_type TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    bar_end_utc TEXT NOT NULL,
                    is_alert INTEGER NOT NULL,
                    score REAL,
                    threshold REAL,
                    quality_status TEXT NOT NULL,
                    assigned_reviewers TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    created_at_utc TEXT NOT NULL
                );
                """
            )
            conn.commit()

    def add_label(
        self,
        item_id: str,
        item_type: str,
        symbol: str,
        bar_end_utc: str,
        label: str,
        reviewer_id: str,
        comment: str = "",
        blind_mode: bool = True,
        model_version: str = "v2",
        now_utc: Optional[str] = None,
    ) -> LabelRecord:
        """Add a new audit label record. Prohibits invalid labels."""
        if label not in VALID_LABELS:
            raise ValueError(f"Invalid label '{label}'. Must be one of {sorted(VALID_LABELS)}")

        label_id = f"lbl_{uuid.uuid4().hex[:12]}"
        ts = now_utc or datetime.now(timezone.utc).isoformat()

        record = LabelRecord(
            label_id=label_id,
            item_id=item_id,
            item_type=item_type,
            symbol=symbol,
            bar_end_utc=bar_end_utc,
            label=label,
            reviewer_id=reviewer_id,
            ts_utc=ts,
            comment=comment,
            blind_mode=blind_mode,
            model_version=model_version,
        )

        with self._get_connection() as conn:
            conn.execute(
                """
                INSERT INTO labels (
                    label_id, item_id, item_type, symbol, bar_end_utc,
                    label, reviewer_id, ts_utc, comment, blind_mode, model_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.label_id,
                    record.item_id,
                    record.item_type,
                    record.symbol,
                    record.bar_end_utc,
                    record.label,
                    record.reviewer_id,
                    record.ts_utc,
                    record.comment,
                    1 if record.blind_mode else 0,
                    record.model_version,
                ),
            )
            conn.commit()

        return record

    def get_effective_labels(self, item_id: Optional[str] = None) -> List[LabelRecord]:
        """Get the latest effective label per (item_id, reviewer_id)."""
        query = """
            SELECT label_id, item_id, item_type, symbol, bar_end_utc,
                   label, reviewer_id, ts_utc, comment, blind_mode, model_version
            FROM (
                SELECT *,
                       ROW_NUMBER() OVER (
                           PARTITION BY item_id, reviewer_id
                           ORDER BY ts_utc DESC
                       ) as rn
                FROM labels
                WHERE (? IS NULL OR item_id = ?)
            )
            WHERE rn = 1
            ORDER BY ts_utc DESC
        """
        with self._get_connection() as conn:
            cur = conn.execute(query, (item_id, item_id))
            rows = cur.fetchall()

        results = []
        for r in rows:
            results.append(
                LabelRecord(
                    label_id=r["label_id"],
                    item_id=r["item_id"],
                    item_type=r["item_type"],
                    symbol=r["symbol"],
                    bar_end_utc=r["bar_end_utc"],
                    label=r["label"],
                    reviewer_id=r["reviewer_id"],
                    ts_utc=r["ts_utc"],
                    comment=r["comment"],
                    blind_mode=bool(r["blind_mode"]),
                    model_version=r["model_version"],
                )
            )
        return results

    def get_audit_history(self, item_id: str) -> List[LabelRecord]:
        """Get complete audit history of all reviews for an item."""
        with self._get_connection() as conn:
            cur = conn.execute(
                """
                SELECT label_id, item_id, item_type, symbol, bar_end_utc,
                       label, reviewer_id, ts_utc, comment, blind_mode, model_version
                FROM labels
                WHERE item_id = ?
                ORDER BY ts_utc ASC
                """,
                (item_id,),
            )
            rows = cur.fetchall()

        return [
            LabelRecord(
                label_id=r["label_id"],
                item_id=r["item_id"],
                item_type=r["item_type"],
                symbol=r["symbol"],
                bar_end_utc=r["bar_end_utc"],
                label=r["label"],
                reviewer_id=r["reviewer_id"],
                ts_utc=r["ts_utc"],
                comment=r["comment"],
                blind_mode=bool(r["blind_mode"]),
                model_version=r["model_version"],
            )
            for r in rows
        ]

    def enqueue_batch(
        self,
        alerts: List[Dict[str, Any]],
        non_alerts: List[Dict[str, Any]],
        alert_ratio: float = 0.5,
        dual_review_ratio: float = 0.2,
        reviewers: Optional[List[str]] = None,
        seed: int = 42,
    ) -> List[QueueItem]:
        """Mix alerts with non-alerts in controlled ratio with reproducible seed."""
        rng = random.Random(seed)
        rev_list = reviewers or ["reviewer_1", "reviewer_2"]

        # Number of non-alerts to sample
        n_alerts = len(alerts)
        if n_alerts == 0:
            target_non_alerts = min(len(non_alerts), 10)
        else:
            # target = n_alerts * (1 - alert_ratio) / alert_ratio
            ratio = max(0.01, min(0.99, alert_ratio))
            target_non_alerts = int(round(n_alerts * (1.0 - ratio) / ratio))

        sampled_non_alerts = rng.sample(non_alerts, min(target_non_alerts, len(non_alerts)))

        combined = []
        for a in alerts:
            combined.append((a, True))
        for na in sampled_non_alerts:
            combined.append((na, False))

        rng.shuffle(combined)

        now_str = datetime.now(timezone.utc).isoformat()
        queue_items: List[QueueItem] = []

        with self._get_connection() as conn:
            for item_data, is_alt in combined:
                item_id = item_data.get("alert_id") or item_data.get("bar_id") or f"item_{uuid.uuid4().hex[:10]}"
                item_type = "alert" if is_alt else "bar"
                symbol = item_data.get("symbol", "UNKNOWN")
                bar_end = item_data.get("bar_end_utc", now_str)
                score = item_data.get("score")
                threshold = item_data.get("threshold")
                quality = item_data.get("quality_status", "ok")

                # Reviewer assignment
                primary = rng.choice(rev_list)
                assigned = [primary]
                # Dual review assignment for >= dual_review_ratio
                if len(rev_list) >= 2 and rng.random() < dual_review_ratio:
                    secondary = rng.choice([r for r in rev_list if r != primary])
                    assigned.append(secondary)

                queue_id = f"q_{uuid.uuid4().hex[:12]}"
                q_item = QueueItem(
                    queue_id=queue_id,
                    item_id=item_id,
                    item_type=item_type,
                    symbol=symbol,
                    bar_end_utc=bar_end,
                    is_alert=is_alt,
                    score=score,
                    threshold=threshold,
                    quality_status=quality,
                    assigned_reviewers=assigned,
                    status="pending",
                    created_at_utc=now_str,
                )
                queue_items.append(q_item)

                conn.execute(
                    """
                    INSERT OR IGNORE INTO labeling_queue (
                        queue_id, item_id, item_type, symbol, bar_end_utc,
                        is_alert, score, threshold, quality_status,
                        assigned_reviewers, status, created_at_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        q_item.queue_id,
                        q_item.item_id,
                        q_item.item_type,
                        q_item.symbol,
                        q_item.bar_end_utc,
                        1 if q_item.is_alert else 0,
                        q_item.score,
                        q_item.threshold,
                        q_item.quality_status,
                        json.dumps(q_item.assigned_reviewers),
                        q_item.status,
                        q_item.created_at_utc,
                    ),
                )
            conn.commit()

        return queue_items

    def get_pending_queue(
        self, reviewer_id: Optional[str] = None, blind: bool = True
    ) -> List[Dict[str, Any]]:
        """Get queue items pending review, optionally masked in blind mode."""
        with self._get_connection() as conn:
            cur = conn.execute(
                """
                SELECT queue_id, item_id, item_type, symbol, bar_end_utc,
                       is_alert, score, threshold, quality_status,
                       assigned_reviewers, status, created_at_utc
                FROM labeling_queue
                WHERE status = 'pending'
                ORDER BY created_at_utc ASC
                """
            )
            rows = cur.fetchall()

        result = []
        for r in rows:
            reviewers = json.loads(r["assigned_reviewers"])
            if reviewer_id and reviewer_id not in reviewers:
                continue

            item = QueueItem(
                queue_id=r["queue_id"],
                item_id=r["item_id"],
                item_type=r["item_type"],
                symbol=r["symbol"],
                bar_end_utc=r["bar_end_utc"],
                is_alert=bool(r["is_alert"]),
                score=r["score"],
                threshold=r["threshold"],
                quality_status=r["quality_status"],
                assigned_reviewers=reviewers,
                status=r["status"],
                created_at_utc=r["created_at_utc"],
            )
            result.append(item.to_dict(blind=blind))

        return result

    def export_journal(self, output_path: Union[str, Path], format: str = "json") -> Path:
        """Export effective labels for legacy journal compatibility."""
        labels = self.get_effective_labels()
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)

        data = [lbl.to_dict() for lbl in labels]
        if format.lower() == "csv":
            if not data:
                out.write_text("", encoding="utf-8")
                return out
            with open(out, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=list(data[0].keys()))
                writer.writeheader()
                writer.writerows(data)
        else:
            with open(out, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)

        return out
