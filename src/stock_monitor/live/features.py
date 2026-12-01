"""Causal live feature extractor for 5-minute bars.

Following CONTRACT.md (items c & d):
- Exact feature order: ("log_return", "range_ratio", "body_ratio", "volume_surprise").
- Exact context order: ("lagged_volatility", "past_trend", "lagged_relative_volume", "time_sin", "time_cos").
- volume_reference: Retrieved in O(1) from frozen reference table (median of past 20 sessions for the slot).
- 100% causal: Only past bars and current bar T are inspected; no future data is touched.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
from typing import Dict, List, Optional, Sequence, Tuple
import numpy as np
import zoneinfo

from .artifacts import FrozenArtifacts
from .models import Bar

ICT_TZ = zoneinfo.ZoneInfo("Asia/Ho_Chi_Minh")

FEATURE_ORDER = ("log_return", "range_ratio", "body_ratio", "volume_surprise")
CONTEXT_ORDER = ("lagged_volatility", "past_trend", "lagged_relative_volume", "time_sin", "time_cos")


def get_slot_for_bar(bar_end_utc: datetime) -> str:
    """Return slot ID in format 'morning:HH:MM' or 'afternoon:HH:MM' (based on bar_start)."""
    # bar_start in ICT
    bar_start_ict = (bar_end_utc - timedelta(minutes=5)).astimezone(ICT_TZ)
    period = "morning" if bar_start_ict.hour < 12 else "afternoon"
    return f"{period}:{bar_start_ict.strftime('%H:%M')}"


class LiveFeatureBuilder:
    """Computes features and context vectors in real-time from Bar objects."""

    def __init__(self, artifacts: FrozenArtifacts) -> None:
        self.artifacts = artifacts

    def compute_single_bar_features(
        self,
        current_bar: Bar,
        previous_close: float,
        volume_reference: float,
    ) -> np.ndarray:
        """Compute the 4-dimensional feature vector for a single bar."""
        if previous_close <= 0:
            raise ValueError(f"previous_close must be positive, got {previous_close}")
        if current_bar.open <= 0 or current_bar.close <= 0:
            raise ValueError("Bar prices must be positive")

        log_return = math.log(current_bar.close / previous_close)
        range_ratio = (current_bar.high - current_bar.low) / current_bar.open
        body_ratio = (current_bar.close - current_bar.open) / current_bar.open
        volume_surprise = math.log1p(current_bar.volume) - math.log1p(volume_reference)

        return np.array([log_return, range_ratio, body_ratio, volume_surprise], dtype=np.float64)

    def build_features_and_context(
        self,
        symbol: str,
        context_bars: Sequence[Bar],
        target_bar: Bar,
    ) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Build model inputs (X, y, context) from context window and target bar.

        Args:
            symbol: Ticker symbol (e.g. 'FPT').
            context_bars: Sequence of (history_length + 1) bars [B_0, B_1, ..., B_N].
                          B_0 provides the previous close for B_1.
                          [B_1, ..., B_N] form the N history feature vectors.
            target_bar: Target bar T (evaluated against B_N).

        Returns:
            X: np.ndarray of shape (N, 4) float64
            y: np.ndarray of shape (4,) float64
            context: np.ndarray of shape (5,) float64
        """
        group = self.artifacts.get_group_for_symbol(symbol)
        req_hist_len = group.history_length
        # We need at least req_hist_len + 1 bars (base bar + N history bars)
        if len(context_bars) < req_hist_len + 1:
            raise ValueError(
                f"Insufficient context bars for {symbol}: need {req_hist_len + 1}, got {len(context_bars)}"
            )

        # Slice the most recent (req_hist_len + 1) bars
        bars = context_bars[-(req_hist_len + 1):]

        # 1. Compute history features
        history_features_list = []
        log_returns_list = []
        last_vol_surprise = 0.0

        for i in range(1, req_hist_len + 1):
            curr = bars[i]
            prev = bars[i - 1]
            slot = get_slot_for_bar(curr.bar_end_utc)
            vol_ref = self.artifacts.get_volume_reference(symbol, slot)
            feat = self.compute_single_bar_features(curr, previous_close=prev.close, volume_reference=vol_ref)
            history_features_list.append(feat)
            log_returns_list.append(feat[0])
            if i == req_hist_len:
                last_vol_surprise = feat[3]

        X = np.stack(history_features_list, axis=0)  # Shape (N, 4)

        # 2. Compute target features (relative to last history bar)
        last_hist_bar = bars[-1]
        target_slot = get_slot_for_bar(target_bar.bar_end_utc)
        target_vol_ref = self.artifacts.get_volume_reference(symbol, target_slot)
        y = self.compute_single_bar_features(target_bar, previous_close=last_hist_bar.close, volume_reference=target_vol_ref)

        # 3. Compute context vector from history
        # Model timestamp context comes from last history bar in Asia/Ho_Chi_Minh
        last_end_ict = last_hist_bar.bar_end_utc.astimezone(ICT_TZ)
        angle = 2.0 * math.pi * (last_end_ict.hour * 60 + last_end_ict.minute) / 1440.0

        log_returns_arr = np.array(log_returns_list, dtype=np.float64)
        lagged_volatility = float(np.std(log_returns_arr, ddof=0))
        past_trend = float(np.mean(log_returns_arr))
        time_sin = math.sin(angle)
        time_cos = math.cos(angle)

        context = np.array(
            [lagged_volatility, past_trend, last_vol_surprise, time_sin, time_cos],
            dtype=np.float64,
        )

        return X, y, context
