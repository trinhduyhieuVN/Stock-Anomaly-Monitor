"""Alert policy evaluating ScoreResult into deduplicated, rate-limited Alerts.

Implements:
1. Deterministic alert_id: sha256(symbol | bar_end_utc | model_version)[:16]
2. Consecutive anomaly aggregation into 'segment' type
3. Cooldown suppression across consecutive bars
4. Rate limiting per channel
5. Suppression on quality_status != ok
6. Shadow mode tagging
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from typing import Any, Deque, Dict, Optional

from stock_monitor.live.config import AlertPolicyConfig
from stock_monitor.live.interfaces import Clock, SystemClock
from stock_monitor.live.models import Alert, Bar, QualityStatus, ScoreResult


def compute_alert_id(symbol: str, bar_end_utc: datetime, model_version: str) -> str:
    """Compute deterministic, idempotent 16-hex-char alert ID."""
    iso = bar_end_utc.astimezone(timezone.utc).isoformat()
    raw = f"{symbol}|{iso}|{model_version}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


@dataclass
class _SymbolState:
    last_alert_bar_end_utc: Optional[datetime] = None
    last_anomaly_bar_end_utc: Optional[datetime] = None
    streak_count: int = 0
    bars_since_last_alert: int = 999999


class AlertPolicy:
    """Evaluates ScoreResult + Bar to generate idempotent, rate-limited Alert objects."""

    def __init__(
        self,
        config: Optional[AlertPolicyConfig] = None,
        clock: Optional[Clock] = None,
    ) -> None:
        self.config = config or AlertPolicyConfig()
        self.clock = clock or SystemClock()
        self._symbol_states: Dict[str, _SymbolState] = {}
        self._dispatch_timestamps: Deque[datetime] = deque()

    def _get_symbol_state(self, symbol: str) -> _SymbolState:
        if symbol not in self._symbol_states:
            self._symbol_states[symbol] = _SymbolState()
        return self._symbol_states[symbol]

    def reset(self) -> None:
        """Reset internal memory state (e.g. at session start or testing)."""
        self._symbol_states.clear()
        self._dispatch_timestamps.clear()

    def evaluate(
        self,
        score_result: ScoreResult,
        bar: Bar,
        prev_bar: Optional[Bar] = None,
        volume_reference: Optional[float] = None,
    ) -> Optional[Alert]:
        """Evaluate inference score and bar to produce an Alert or None.

        Returns:
            Alert if an anomaly is detected or quality violation occurred.
            None if normal non-anomalous bar with OK quality.
        """
        now_utc = self.clock.now_utc()
        symbol = score_result.symbol
        state = self._get_symbol_state(symbol)
        state.bars_since_last_alert += 1

        alert_id = compute_alert_id(symbol, score_result.target_bar_end_utc, score_result.model_version)

        # 1. Quality check
        if bar.quality_status != QualityStatus.OK:
            state.streak_count = 0
            payload = self._build_payload(
                bar=bar,
                score_result=score_result,
                prev_bar=prev_bar,
                volume_reference=volume_reference,
                anomaly_type=score_result.anomaly_type,
                priority="normal",
                streak=0,
            )
            return Alert(
                alert_id=alert_id,
                symbol=symbol,
                bar_end_utc=score_result.target_bar_end_utc,
                anomaly_score=score_result.anomaly_score,
                threshold=score_result.threshold_used,
                anomaly_type=score_result.anomaly_type,
                model_version=score_result.model_version,
                quality_status=bar.quality_status,
                payload=payload,
                created_at_utc=now_utc,
                suppressed=True,
                suppressed_reason=f"quality_status_{bar.quality_status.value}",
            )

        # 2. Check if anomaly detected
        if not score_result.is_anomaly:
            state.streak_count = 0
            return None

        # 3. Anomaly streak and type aggregation
        is_consecutive = False
        if state.last_anomaly_bar_end_utc is not None:
            delta_s = (score_result.target_bar_end_utc - state.last_anomaly_bar_end_utc).total_seconds()
            if abs(delta_s - 300.0) < 1.0:
                is_consecutive = True

        if is_consecutive:
            state.streak_count += 1
        else:
            state.streak_count = 1
        state.last_anomaly_bar_end_utc = score_result.target_bar_end_utc

        effective_anomaly_type = score_result.anomaly_type
        if state.streak_count > 1:
            effective_anomaly_type = "segment"

        # 4. Priority
        is_high_priority = (
            effective_anomaly_type == "segment"
            or (score_result.threshold_used > 0 and score_result.anomaly_score >= score_result.threshold_used * 1.5)
        )
        priority = "high" if is_high_priority else "normal"

        # 5. Build payload
        payload = self._build_payload(
            bar=bar,
            score_result=score_result,
            prev_bar=prev_bar,
            volume_reference=volume_reference,
            anomaly_type=effective_anomaly_type,
            priority=priority,
            streak=state.streak_count,
        )

        # 6. Suppression checks: Cooldown & Rate Limiting
        suppressed = False
        suppressed_reason: Optional[str] = None

        # Check cooldown
        if state.bars_since_last_alert < self.config.dedupe_cooldown_bars:
            suppressed = True
            suppressed_reason = "cooldown_active"
        else:
            # Check rate limit (sliding 60 seconds)
            one_min_ago = now_utc - timedelta(seconds=60)
            while self._dispatch_timestamps and self._dispatch_timestamps[0] < one_min_ago:
                self._dispatch_timestamps.popleft()

            if len(self._dispatch_timestamps) >= self.config.rate_limit_per_minute:
                suppressed = True
                suppressed_reason = "rate_limit_exceeded"

        if not suppressed:
            state.bars_since_last_alert = 0
            state.last_alert_bar_end_utc = score_result.target_bar_end_utc
            self._dispatch_timestamps.append(now_utc)

        return Alert(
            alert_id=alert_id,
            symbol=symbol,
            bar_end_utc=score_result.target_bar_end_utc,
            anomaly_score=score_result.anomaly_score,
            threshold=score_result.threshold_used,
            anomaly_type=effective_anomaly_type,
            model_version=score_result.model_version,
            quality_status=bar.quality_status,
            payload=payload,
            created_at_utc=now_utc,
            suppressed=suppressed,
            suppressed_reason=suppressed_reason,
        )

    def _build_payload(
        self,
        bar: Bar,
        score_result: ScoreResult,
        prev_bar: Optional[Bar],
        volume_reference: Optional[float],
        anomaly_type: str,
        priority: str,
        streak: int,
    ) -> Dict[str, Any]:
        pct_change = 0.0
        if prev_bar is not None and prev_bar.close > 0:
            pct_change = ((bar.close - prev_bar.close) / prev_bar.close) * 100.0

        vol_ref = volume_reference if (volume_reference is not None and volume_reference > 0) else None
        vol_ratio = (bar.volume / vol_ref) if vol_ref else 1.0

        channel = "internal" if self.config.shadow_mode else "public"

        return {
            "symbol": bar.symbol,
            "bar_start_utc": bar.bar_start_utc.isoformat(),
            "bar_end_utc": bar.bar_end_utc.isoformat(),
            "open": float(bar.open),
            "high": float(bar.high),
            "low": float(bar.low),
            "close": float(bar.close),
            "volume": float(bar.volume),
            "pct_change": float(round(pct_change, 2)),
            "volume_reference": float(vol_ref) if vol_ref else None,
            "volume_ratio": float(round(vol_ratio, 2)),
            "anomaly_score": float(round(score_result.anomaly_score, 4)),
            "threshold": float(round(score_result.threshold_used, 4)),
            "anomaly_type": anomaly_type,
            "priority": priority,
            "channel": channel,
            "shadow_mode": self.config.shadow_mode,
            "streak": streak,
            "component_scores": {k: float(round(v, 4)) for k, v in score_result.component_scores.items()},
        }
