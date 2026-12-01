"""Shadow logger and cryptographic receipt hash chain for Stock Anomaly Monitor.

Every inference and bar closure in Shadow Mode generates an immutable receipt.
Receipts are chained via SHA-256 hashes to guarantee tamper evidence.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

logger = logging.getLogger(__name__)

GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class Receipt:
    """Immutable audit receipt for a single scoring / bar event."""

    receipt_id: str
    seq: int
    symbol: str
    bar_end_utc: str
    recv_ts: str
    provider: str
    manifest_hash: str
    input_hash: str
    inference_ms: float
    quality_status: str
    score_result: Optional[Dict[str, Any]]
    alert_status: Optional[Dict[str, Any]]
    prev_receipt_hash: str
    receipt_hash: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> Receipt:
        return cls(**data)


def compute_payload_hash(payload: Dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hash of receipt contents excluding receipt_hash."""
    clean = {k: v for k, v in payload.items() if k != "receipt_hash"}
    canonical_json = json.dumps(clean, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()


def compute_input_hash(features_or_window: Any) -> str:
    """Compute deterministic SHA-256 hash of normalized input window/features."""
    if isinstance(features_or_window, (list, tuple)):
        # Normalize floats to 8 decimal places
        tokens = []
        for x in features_or_window:
            if isinstance(x, (int, float)):
                tokens.append(f"{float(x):.8f}")
            elif isinstance(x, (list, tuple)):
                tokens.append(",".join(f"{float(y):.8f}" for y in x))
            else:
                tokens.append(str(x))
        raw = "|".join(tokens)
    elif isinstance(features_or_window, dict):
        raw = json.dumps(features_or_window, sort_keys=True, separators=(",", ":"))
    else:
        raw = str(features_or_window)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ShadowLogger:
    """Manages append-only daily receipt log files with cryptographic hash chaining."""

    def __init__(self, base_dir: Union[str, Path] = ".local/live/receipts") -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._current_date: Optional[str] = None
        self._prev_hash: str = GENESIS_HASH
        self._seq: int = 0
        self._file_handle: Optional[Any] = None

    def _get_target_file(self, date_str: str) -> Path:
        day_dir = self.base_dir / date_str
        day_dir.mkdir(parents=True, exist_ok=True)
        return day_dir / "receipts.jsonl"

    def _ensure_active_file(self, date_str: str) -> None:
        if self._current_date == date_str and self._file_handle and not self._file_handle.closed:
            return

        if self._file_handle and not self._file_handle.closed:
            self._file_handle.flush()
            self._file_handle.close()

        self._current_date = date_str
        file_path = self._get_target_file(date_str)

        # Recover prev_hash and seq if file already exists
        if file_path.exists() and file_path.stat().st_size > 0:
            last_receipt = self._read_last_receipt(file_path)
            if last_receipt:
                self._prev_hash = last_receipt.receipt_hash
                self._seq = last_receipt.seq + 1
            else:
                self._prev_hash = GENESIS_HASH
                self._seq = 1
        else:
            self._prev_hash = GENESIS_HASH
            self._seq = 1

        self._file_handle = open(file_path, "a", encoding="utf-8")

    def _read_last_receipt(self, file_path: Path) -> Optional[Receipt]:
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                lines = [line.strip() for line in f if line.strip()]
                if not lines:
                    return None
                data = json.loads(lines[-1])
                return Receipt.from_dict(data)
        except Exception as e:
            logger.warning("Could not read last receipt from %s: %s", file_path, e)
            return None

    def log(
        self,
        symbol: str,
        bar_end_utc: datetime,
        recv_ts: datetime,
        provider: str,
        manifest_hash: str,
        input_data: Any,
        inference_ms: float,
        quality_status: str,
        score_result: Optional[Dict[str, Any]] = None,
        alert_status: Optional[Dict[str, Any]] = None,
    ) -> Receipt:
        """Create and append an immutable, cryptographically chained receipt."""
        date_str = bar_end_utc.strftime("%Y-%m-%d")
        self._ensure_active_file(date_str)

        input_h = compute_input_hash(input_data)
        receipt_id = f"rcpt_{date_str}_{self._seq:06d}_{symbol}"

        payload = {
            "receipt_id": receipt_id,
            "seq": self._seq,
            "symbol": symbol,
            "bar_end_utc": bar_end_utc.isoformat(),
            "recv_ts": recv_ts.isoformat(),
            "provider": provider,
            "manifest_hash": manifest_hash,
            "input_hash": input_h,
            "inference_ms": round(float(inference_ms), 4),
            "quality_status": quality_status,
            "score_result": score_result,
            "alert_status": alert_status,
            "prev_receipt_hash": self._prev_hash,
        }

        curr_hash = compute_payload_hash(payload)
        receipt = Receipt(
            receipt_id=receipt_id,
            seq=self._seq,
            symbol=symbol,
            bar_end_utc=bar_end_utc.isoformat(),
            recv_ts=recv_ts.isoformat(),
            provider=provider,
            manifest_hash=manifest_hash,
            input_hash=input_h,
            inference_ms=round(float(inference_ms), 4),
            quality_status=quality_status,
            score_result=score_result,
            alert_status=alert_status,
            prev_receipt_hash=self._prev_hash,
            receipt_hash=curr_hash,
        )

        line = json.dumps(receipt.to_dict(), ensure_ascii=False)
        assert self._file_handle is not None
        self._file_handle.write(line + "\n")
        self._file_handle.flush()

        self._prev_hash = curr_hash
        self._seq += 1
        return receipt

    def close(self) -> None:
        if self._file_handle and not self._file_handle.closed:
            self._file_handle.flush()
            self._file_handle.close()
            self._file_handle = None


def verify_receipts(file_or_dir: Union[str, Path]) -> Tuple[bool, List[str]]:
    """Verify cryptographic integrity of a receipts.jsonl file.

    Returns:
        (is_valid, error_list)
    """
    path = Path(file_or_dir)
    if path.is_dir():
        target = path / "receipts.jsonl"
        if not target.exists():
            # Check subdirectories
            files = sorted(path.glob("**/receipts.jsonl"))
            if not files:
                return True, []
            all_valid = True
            all_errors = []
            for f in files:
                v, errs = verify_receipts(f)
                if not v:
                    all_valid = False
                    all_errors.extend(errs)
            return all_valid, all_errors
        path = target

    if not path.exists():
        return True, []

    errors: List[str] = []
    prev_hash = GENESIS_HASH
    expected_seq = 1

    try:
        with open(path, "r", encoding="utf-8") as f:
            for line_no, raw_line in enumerate(f, start=1):
                raw_line = raw_line.strip()
                if not raw_line:
                    continue
                try:
                    data = json.loads(raw_line)
                except Exception as e:
                    errors.append(f"Line {line_no}: Invalid JSON ({e})")
                    return False, errors

                actual_hash = data.get("receipt_hash")
                declared_prev = data.get("prev_receipt_hash")
                seq = data.get("seq")

                if seq != expected_seq:
                    errors.append(
                        f"Line {line_no}: Sequence mismatch: expected {expected_seq}, got {seq}"
                    )

                if declared_prev != prev_hash:
                    errors.append(
                        f"Line {line_no}: Broken chain! Declared prev {declared_prev}, actual prev {prev_hash}"
                    )

                recomputed = compute_payload_hash(data)
                if recomputed != actual_hash:
                    errors.append(
                        f"Line {line_no}: Hash tampering detected! Recorded {actual_hash}, recomputed {recomputed}"
                    )

                prev_hash = actual_hash
                expected_seq += 1

    except Exception as e:
        errors.append(f"Failed to read {path}: {e}")
        return False, errors

    return (len(errors) == 0), errors
