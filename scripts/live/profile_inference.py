"""Inference latency profiler for Stock Anomaly Monitor Live v2.

Measures individual execution phases across >= 200 iterations (discarding first 10 warmup runs):
1. Import & Model Load (One-time startup)
2. Feature & Context Extraction
3. Neural Network Forward Pass
4. Post-processing & Anomaly Scoring

Reports p50, p95, p99 latencies for single-symbol and 8-symbol batch, comparing against perf_budget:
- per_symbol_ms_p95: 50.0 ms
- batch8_ms_p95: 300.0 ms
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import time
from typing import List, Tuple
import numpy as np

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("profile_inference")


def run_profile(iterations: int = 250, warmup: int = 10) -> dict:
    repo_root = Path(__file__).resolve().parents[2]

    # 1. Measure Startup Time (Import + Artifact Verification + Weight Loading)
    t_start = time.perf_counter()
    from stock_monitor.live.artifacts import FrozenArtifacts
    from stock_monitor.live.features import LiveFeatureBuilder
    from stock_monitor.live.inference_torch import PersistentTorchInferenceEngine
    from stock_monitor.live.models import Bar, MinuteStatus, QualityStatus

    artifacts = FrozenArtifacts.load(repo_root=repo_root)
    engine = PersistentTorchInferenceEngine(artifacts=artifacts, num_threads=1)
    t_startup = (time.perf_counter() - t_start) * 1000.0  # ms

    logger.info("One-time Startup & Model Load: %.2f ms", t_startup)

    # Prepare synthetic bars for 8 symbols
    symbols = ["FPT", "HPG", "VCB", "ACB", "MBB", "SSI", "TCB", "VNM"]
    t0 = datetime(2026, 10, 14, 2, 15, 0, tzinfo=timezone.utc)

    def generate_dummy_bars(sym: str, count: int) -> List[Bar]:
        bars = []
        for i in range(count):
            end_t = t0 + timedelta(minutes=5 * (i + 1))
            start_t = end_t - timedelta(minutes=5)
            bars.append(
                Bar(
                    symbol=sym,
                    bar_start_utc=start_t,
                    bar_end_utc=end_t,
                    open=100.0 + i * 0.1,
                    high=101.0 + i * 0.1,
                    low=99.5 + i * 0.1,
                    close=100.5 + i * 0.1,
                    volume=50000 + i * 100,
                    is_complete=True,
                    minute_status=(MinuteStatus.PRESENT,) * 5,
                    quality_status=QualityStatus.OK,
                    close_reason="watermark",
                    session_id="morning",
                    period="morning",
                )
            )
        return bars

    dummy_data = {}
    for sym in symbols:
        grp = artifacts.get_group_for_symbol(sym)
        bars = generate_dummy_bars(sym, grp.history_length + 2)
        context_bars = bars[:-1]
        target_bar = bars[-1]
        dummy_data[sym] = (context_bars, target_bar)

    # 2. Benchmark Single Symbol (FPT)
    single_latencies = []
    fpt_ctx, fpt_target = dummy_data["FPT"]
    batch_single = [("FPT", fpt_ctx, fpt_target)]

    for it in range(iterations):
        t1 = time.perf_counter()
        _ = engine.score(batch_single)
        elapsed = (time.perf_counter() - t1) * 1000.0
        if it >= warmup:
            single_latencies.append(elapsed)

    # 3. Benchmark 8-Symbol Batch
    batch8_latencies = []
    batch_8 = [(sym, dummy_data[sym][0], dummy_data[sym][1]) for sym in symbols]

    for it in range(iterations):
        t1 = time.perf_counter()
        _ = engine.score(batch_8)
        elapsed = (time.perf_counter() - t1) * 1000.0
        if it >= warmup:
            batch8_latencies.append(elapsed)

    def stats(arr: List[float]) -> dict:
        return {
            "p50": float(np.percentile(arr, 50)),
            "p95": float(np.percentile(arr, 95)),
            "p99": float(np.percentile(arr, 99)),
            "mean": float(np.mean(arr)),
            "min": float(np.min(arr)),
            "max": float(np.max(arr)),
        }

    single_stats = stats(single_latencies)
    batch8_stats = stats(batch8_latencies)

    results = {
        "startup_ms": t_startup,
        "single_symbol_ms": single_stats,
        "batch8_ms": batch8_stats,
        "perf_budget": {
            "per_symbol_ms_p95": 50.0,
            "batch8_ms_p95": 300.0,
        },
        "budget_passed": (
            single_stats["p95"] <= 50.0 and batch8_stats["p95"] <= 300.0
        ),
    }

    logger.info("=== BENCHMARK RESULTS (Iterations: %d, Warmup: %d) ===", iterations, warmup)
    logger.info(
        "Single Symbol (FPT): p50=%.2f ms | p95=%.2f ms | p99=%.2f ms (Budget: 50.0 ms)",
        single_stats["p50"],
        single_stats["p95"],
        single_stats["p99"],
    )
    logger.info(
        "Batch 8 Symbols:     p50=%.2f ms | p95=%.2f ms | p99=%.2f ms (Budget: 300.0 ms)",
        batch8_stats["p50"],
        batch8_stats["p95"],
        batch8_stats["p99"],
    )
    logger.info("Budget Passed: %s", results["budget_passed"])

    return results


if __name__ == "__main__":
    run_profile()
