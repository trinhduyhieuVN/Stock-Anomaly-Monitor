"""Tests for ShadowLogger receipt chaining, ReviewStore immutability triggers,
blind calibration queue, and statistical formulas (Wilson CI & Cohen's kappa).
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import pytest
from fastapi.testclient import TestClient

from stock_monitor.live.api.app import create_app
from stock_monitor.live.config import LiveConfig
from stock_monitor.live.engine import LiveEngine
from tests.live.conftest import FakeClock
from stock_monitor.live.review_store import ReviewStore
from stock_monitor.live.shadow_logger import ShadowLogger, verify_receipts
from scripts.live.generate_pilot_report import compute_cohens_kappa, wilson_score_interval


def test_shadow_logger_hash_chain_integrity(tmp_path: Path) -> None:
    """Verify cryptographic receipt chain creation and tamper detection."""
    receipts_dir = tmp_path / "receipts"
    logger = ShadowLogger(base_dir=receipts_dir)

    t0 = datetime(2026, 10, 15, 9, 20, 0, tzinfo=timezone.utc)

    # 1. Log 3 consecutive receipts
    r1 = logger.log(
        symbol="FPT",
        bar_end_utc=t0,
        recv_ts=t0,
        provider="mock",
        manifest_hash="hash_v2",
        input_data=[100.0, 101.0, 102.0],
        inference_ms=1.5,
        quality_status="ok",
        score_result={"score": 0.85},
    )
    r2 = logger.log(
        symbol="SSI",
        bar_end_utc=t0,
        recv_ts=t0,
        provider="mock",
        manifest_hash="hash_v2",
        input_data=[35.0, 35.5, 36.0],
        inference_ms=1.2,
        quality_status="ok",
        score_result={"score": 0.30},
    )
    r3 = logger.log(
        symbol="HPG",
        bar_end_utc=t0,
        recv_ts=t0,
        provider="mock",
        manifest_hash="hash_v2",
        input_data=[28.0, 28.2, 28.5],
        inference_ms=1.1,
        quality_status="ok",
        score_result={"score": 0.95},
        alert_status={"alert_id": "alt_123", "suppressed": False},
    )
    logger.close()

    # 2. Check chain linkage
    assert r1.prev_receipt_hash == "0" * 64
    assert r2.prev_receipt_hash == r1.receipt_hash
    assert r3.prev_receipt_hash == r2.receipt_hash

    # 3. Verify clean chain passes
    is_valid, errors = verify_receipts(receipts_dir / "2026-10-15")
    assert is_valid is True
    assert len(errors) == 0

    # 4. Tamper test: modify one character in receipt #2
    receipts_file = receipts_dir / "2026-10-15" / "receipts.jsonl"
    lines = receipts_file.read_text(encoding="utf-8").splitlines()
    corrupted_data = json.loads(lines[1])
    corrupted_data["inference_ms"] = 999.99  # tampered field
    lines[1] = json.dumps(corrupted_data)
    receipts_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 5. Verify fails with tampering detection
    is_valid_after_tamper, errors_after_tamper = verify_receipts(receipts_file)
    assert is_valid_after_tamper is False
    assert any("tampering" in err.lower() or "broken chain" in err.lower() for err in errors_after_tamper)


def test_review_store_triggers_block_update_and_delete(tmp_path: Path) -> None:
    """Ensure SQLite triggers strictly prevent UPDATE and DELETE on labels table."""
    db_file = tmp_path / "review_test.sqlite"
    store = ReviewStore(db_path=db_file)

    # 1. Insert initial label
    rec1 = store.add_label(
        item_id="item_001",
        item_type="alert",
        symbol="FPT",
        bar_end_utc="2026-10-15T09:20:00Z",
        label="noteworthy",
        reviewer_id="reviewer_1",
        comment="Initial assessment",
        now_utc="2026-10-15T09:20:00Z",
    )
    assert rec1.label == "noteworthy"

    # 2. Attempt raw UPDATE query -> must raise OperationalError from trigger
    conn = sqlite3.connect(str(db_file))
    with pytest.raises(sqlite3.DatabaseError) as exc_info:
        conn.execute("UPDATE labels SET label='ordinary' WHERE item_id='item_001'")
    assert "Audit violation: UPDATE is prohibited" in str(exc_info.value)

    # 3. Attempt raw DELETE query -> must raise OperationalError from trigger
    with pytest.raises(sqlite3.DatabaseError) as exc_info:
        conn.execute("DELETE FROM labels WHERE item_id='item_001'")
    assert "Audit violation: DELETE is prohibited" in str(exc_info.value)
    conn.close()

    # 4. Append a corrected review (latest effective state preserved with audit trail)
    rec2 = store.add_label(
        item_id="item_001",
        item_type="alert",
        symbol="FPT",
        bar_end_utc="2026-10-15T09:20:00Z",
        label="ordinary",
        reviewer_id="reviewer_1",
        comment="Revised assessment after deep dive",
        now_utc="2026-10-15T09:25:00Z",
    )

    history = store.get_audit_history("item_001")
    assert len(history) == 2
    assert history[0].label == "noteworthy"
    assert history[1].label == "ordinary"

    effective = store.get_effective_labels("item_001")
    assert len(effective) == 1
    assert effective[0].label == "ordinary"


def test_labeling_queue_reproducible_mixing_and_dual_review(tmp_path: Path) -> None:
    """Ensure calibration queue mixes alerts & regular bars reproducibly with >= 20% dual review."""
    db_file = tmp_path / "queue_test.sqlite"
    store = ReviewStore(db_path=db_file)

    alerts = [{"alert_id": f"alt_{i}", "symbol": "FPT", "score": 0.9} for i in range(10)]
    non_alerts = [{"bar_id": f"bar_{i}", "symbol": "FPT", "score": 0.1} for i in range(50)]

    # 1. Enqueue with seed 42
    queue = store.enqueue_batch(
        alerts=alerts,
        non_alerts=non_alerts,
        alert_ratio=0.5,
        dual_review_ratio=0.3,
        reviewers=["rev_A", "rev_B"],
        seed=42,
    )

    assert len(queue) == 20  # 10 alerts + 10 sampled non-alerts

    # 2. Check blind mode masks sensitive fields
    pending_blind = store.get_pending_queue(blind=True)
    for item in pending_blind:
        assert item["is_alert"] is None
        assert item["score"] is None
        assert item["threshold"] is None

    # 3. Check dual review proportion >= 20%
    dual_count = sum(1 for item in queue if len(item.assigned_reviewers) >= 2)
    assert dual_count >= 4  # 30% of 20 = ~6 items >= 4 (20%)


def test_statistical_formulas_wilson_and_kappa() -> None:
    """Verify statistical correctness of Wilson confidence interval and Cohen's kappa."""
    # 1. Wilson score interval
    # Case: 0 successes out of 10
    p, low, high = wilson_score_interval(0, 10)
    assert p == 0.0
    assert low == 0.0
    assert 0.25 < high < 0.35

    # Case: 10 successes out of 10
    p, low, high = wilson_score_interval(10, 10)
    assert p == 1.0
    assert 0.65 < low < 0.75
    assert math.isclose(high, 1.0, rel_tol=1e-7)

    # Case: 50 out of 100
    p, low, high = wilson_score_interval(50, 100)
    assert p == 0.5
    assert 0.39 < low < 0.42
    assert 0.58 < high < 0.61

    # 2. Cohen's Kappa
    # Perfect agreement
    r1 = ["noteworthy", "ordinary", "ordinary", "noteworthy"]
    r2 = ["noteworthy", "ordinary", "ordinary", "noteworthy"]
    assert compute_cohens_kappa(r1, r2) == 1.0

    # Partial agreement
    r1 = ["noteworthy"] * 10 + ["ordinary"] * 10
    r2 = ["noteworthy"] * 8 + ["ordinary"] * 2 + ["ordinary"] * 10
    kappa = compute_cohens_kappa(r1, r2)
    assert 0.7 < kappa < 0.9


def test_api_review_endpoints_with_token_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Test FastAPI review endpoints and token security."""
    monkeypatch.setenv("STOCK_MONITOR_API_TOKEN", "valid-secret-token")

    clock = FakeClock()
    config = LiveConfig(
        db_path=str(tmp_path / "live.db"),
        receipts_dir=str(tmp_path / "receipts"),
        symbols=["FPT"],
    )
    engine = LiveEngine(config=config, clock=clock, shadow=True)
    app = create_app(engine)
    client = TestClient(app)

    # 1. Post label without token -> 401 Unauthorized
    payload = {
        "item_id": "alt_test_001",
        "item_type": "alert",
        "symbol": "FPT",
        "bar_end_utc": "2026-10-15T09:20:00Z",
        "label": "noteworthy",
        "reviewer_id": "reviewer_1",
    }
    resp_no_token = client.post("/api/v1/review/label", json=payload)
    assert resp_no_token.status_code == 401

    # 2. Post label with invalid token -> 401 Unauthorized
    resp_bad_token = client.post(
        "/api/v1/review/label",
        json=payload,
        headers={"X-API-Token": "wrong-token"},
    )
    assert resp_bad_token.status_code == 401

    # 3. Post label with valid token -> 201 Created
    resp_valid = client.post(
        "/api/v1/review/label",
        json=payload,
        headers={"X-API-Token": "valid-secret-token"},
    )
    assert resp_valid.status_code == 201
    assert resp_valid.json()["label"]["label"] == "noteworthy"

    # 4. Query effective labels
    resp_labels = client.get("/api/v1/review/labels?item_id=alt_test_001")
    assert resp_labels.status_code == 200
    labels = resp_labels.json()
    assert len(labels) == 1
    assert labels[0]["item_id"] == "alt_test_001"

    # 5. Query receipt verification
    resp_verify = client.get("/api/v1/receipts/verify")
    assert resp_verify.status_code == 200
    assert resp_verify.json()["valid"] is True
