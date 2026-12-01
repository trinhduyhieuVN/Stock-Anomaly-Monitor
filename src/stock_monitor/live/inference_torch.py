"""Persistent PyTorch inference engine with frozen weights and pre-scaled tensors.

Following CONTRACT.md (item e) & Architecture v2:
- Loads model weights and scalers ONCE at initialization into RAM.
- Executes strictly within torch.inference_mode().
- Configurable CPU thread count (default: 1 for deterministic, contention-free execution).
- Multi-dimensional Student-t Negative Log-Likelihood (NLL) with df=5.0.
- Evaluates anomaly against frozen 98th-quantile validation thresholds.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Dict, List, Optional, Sequence, Tuple
import numpy as np
import torch

from .artifacts import FrozenArtifacts, ModelGroup
from .features import FEATURE_ORDER, LiveFeatureBuilder
from .interfaces import InferenceEngine as InferenceEngineProtocol
from .models import Bar, ScoreResult

logger = logging.getLogger(__name__)


class PersistentTorchInferenceEngine:
    """Persistent scoring engine serving both base-3 and watchlist-5 model groups."""

    def __init__(
        self,
        artifacts: FrozenArtifacts,
        num_threads: int = 1,
    ) -> None:
        self.artifacts = artifacts
        self.num_threads = num_threads
        torch.set_num_threads(num_threads)
        self.feature_builder = LiveFeatureBuilder(artifacts=artifacts)

    def score(
        self,
        batch: Sequence[Tuple[str, Sequence[Bar], Bar]],
    ) -> List[ScoreResult]:
        """Score a batch of items [(symbol, context_bars, target_bar)]."""
        if not batch:
            return []

        results: List[ScoreResult] = []
        now_utc = datetime.now(timezone.utc)

        # Group batch items by ModelGroup to vectorize/batch forward passes
        grouped_items: Dict[str, List[Tuple[int, str, Sequence[Bar], Bar]]] = {}
        for idx, (symbol, context_bars, target_bar) in enumerate(batch):
            grp = self.artifacts.get_group_for_symbol(symbol)
            grouped_items.setdefault(grp.name, []).append((idx, symbol, context_bars, target_bar))

        with torch.inference_mode():
            for grp_name, items in grouped_items.items():
                group = self.artifacts.groups[grp_name]
                model = group.model
                scalers = group.scalers
                hist_len = group.history_length

                X_list, y_list, ctx_list, sym_indices_list = [], [], [], []
                valid_items = []

                for idx, symbol, context_bars, target_bar in items:
                    try:
                        X, y, ctx = self.feature_builder.build_features_and_context(
                            symbol=symbol,
                            context_bars=context_bars,
                            target_bar=target_bar,
                        )
                        X_list.append(X)
                        y_list.append(y)
                        ctx_list.append(ctx)
                        sym_indices_list.append(group.symbol_indices.get(symbol.upper(), 0))
                        valid_items.append((idx, symbol, target_bar))
                    except Exception as exc:
                        logger.error("Feature building failed for %s at %s: %s", symbol, target_bar.bar_end_utc, exc)

                if not valid_items:
                    continue

                # Standardize using frozen scalers
                X_arr = np.array(X_list, dtype=np.float64)  # Shape (B, N, 4)
                y_arr = np.array(y_list, dtype=np.float64)  # Shape (B, 4)
                ctx_arr = np.array(ctx_list, dtype=np.float64)  # Shape (B, 5)

                B_count = len(valid_items)
                X_scaled = scalers["feature"].transform(X_arr.reshape(-1, 4)).reshape(B_count, hist_len, 4)
                y_scaled = scalers["feature"].transform(y_arr)
                ctx_scaled = scalers["context"].transform(ctx_arr)

                # Convert to PyTorch tensors
                t_history = torch.tensor(X_scaled, dtype=torch.float32)
                t_target = torch.tensor(y_scaled, dtype=torch.float32)
                t_context = torch.tensor(ctx_scaled, dtype=torch.float32)
                t_symbols = torch.tensor(sym_indices_list, dtype=torch.long)

                # Forward pass
                location, scale = model(t_history, t_context, t_symbols)

                # Negative Log-Likelihood under Student-t (df=5.0)
                dist = torch.distributions.StudentT(5.0, location, scale)
                component_nll = -dist.log_prob(t_target)  # Shape (B, 4)
                total_nll = component_nll.sum(dim=1).cpu().numpy()  # Shape (B,)
                comp_nll_np = component_nll.cpu().numpy()

                for i, (orig_idx, symbol, target_bar) in enumerate(valid_items):
                    score_val = float(total_nll[i])
                    threshold = group.thresholds.get(symbol.upper(), self.artifacts.get_threshold(symbol.upper()))
                    is_anomaly = bool(score_val > threshold)
                    anomaly_type = "point" if is_anomaly else "normal"

                    comp_dict = {
                        FEATURE_ORDER[d]: float(comp_nll_np[i, d])
                        for d in range(4)
                    }

                    res = ScoreResult(
                        symbol=symbol.upper(),
                        target_bar_end_utc=target_bar.bar_end_utc,
                        is_anomaly=is_anomaly,
                        anomaly_score=score_val,
                        threshold_used=threshold,
                        anomaly_type=anomaly_type,
                        model_version=self.artifacts.model_version,
                        component_scores=comp_dict,
                        scored_at_utc=now_utc,
                    )
                    results.append((orig_idx, res))

        # Re-sort results to preserve original batch order
        results.sort(key=lambda x: x[0])
        return [r for _, r in results]
