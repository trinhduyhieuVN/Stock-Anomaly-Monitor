"""Generate a realistic trading session tape with price/volume anomalies and populate the review queue.

Usage:
    python scripts/live/generate_demo_session.py
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import random

from stock_monitor.live.artifacts import FrozenArtifacts
from stock_monitor.live.config import LiveConfig, load_live_config
from stock_monitor.live.engine import LiveEngine, LiveEngineMode
from stock_monitor.live.models import RawEvent
from stock_monitor.live.review_store import ReviewStore
from stock_monitor.live.tape import TapeWriter


class DemoClock:
    def __init__(self, start_utc: datetime) -> None:
        self._current_time = start_utc

    def now_utc(self) -> datetime:
        return self._current_time

    def set_time(self, dt: datetime) -> None:
        self._current_time = dt

    def advance(self, seconds: float) -> None:
        self._current_time += timedelta(seconds=seconds)

    async def sleep(self, seconds: float) -> None:
        self.advance(seconds)


def create_demo_tape(output_dir: Path) -> None:
    """Create a realistic morning session tape with anomalies."""
    writer = TapeWriter(base_dir=output_dir, source="hose_feed")
    t_start = datetime(2026, 10, 15, 2, 15, 0, tzinfo=timezone.utc)  # 09:15 ICT

    symbols = ["FPT", "SSI", "HPG", "VCB"]
    base_prices = {"FPT": 130000.0, "SSI": 36000.0, "HPG": 28000.0, "VCB": 92000.0}

    seq = 1
    # 20 bars (100 minutes from 09:15 to 10:55)
    for bar_idx in range(20):
        for m in range(5):
            ev_time = t_start + timedelta(minutes=bar_idx * 5 + m)
            recv_time = ev_time + timedelta(milliseconds=random.randint(50, 250))

            for sym in symbols:
                base = base_prices[sym]
                # Inject intentional anomaly at bar 15 for FPT and bar 17 for SSI
                if sym == "FPT" and bar_idx == 15:
                    p = base * 1.065  # +6.5% spike
                    vol = random.randint(450_000, 800_000)
                elif sym == "SSI" and bar_idx == 17:
                    p = base * 0.94  # -6% sudden plunge
                    vol = random.randint(600_000, 1_200_000)
                else:
                    drift = random.uniform(-0.003, 0.003)
                    p = base * (1.0 + drift)
                    vol = random.randint(15_000, 45_000)

                ev = RawEvent(
                    symbol=sym,
                    event_time_utc=ev_time,
                    recv_time_utc=recv_time,
                    source="hose_feed",
                    seq=seq,
                    payload={
                        "symbol": sym,
                        "open": round(p * 0.999, 1),
                        "high": round(p * 1.003, 1),
                        "low": round(p * 0.997, 1),
                        "close": round(p, 1),
                        "volume": vol,
                    },
                )
                writer.write_event(ev)
                seq += 1

    writer.flush()
    writer.close()
    print(f"[OK] Demo tape generated with {seq - 1} market events at {output_dir}")


async def replay_and_populate_queue() -> None:
    tape_dir = Path(".local/live/tape_demo")
    create_demo_tape(tape_dir)

    cfg = load_live_config()
    artifacts = FrozenArtifacts.load()

    # Replay tape through engine to produce bars, inference scores, and alerts
    t0 = datetime(2026, 10, 15, 2, 15, 0, tzinfo=timezone.utc)
    clock = DemoClock(start_utc=t0)

    engine = LiveEngine(
        config=cfg,
        clock=clock,
        mode=LiveEngineMode.REPLAY,
        artifacts=artifacts,
    )

    print("[INFO] Replaying demo session tape through engine...")
    await engine.replay_tape(tape_dir=tape_dir, speed="max")
    print(f"[INFO] Replay finished. Closed {sum(engine.metrics.bars_closed_total.values())} bars. Generated {len(engine.recent_alerts)} alerts.")

    # Populate review store queue
    store = engine.review_store
    alerts_data = [
        {
            "alert_id": a.alert_id,
            "symbol": a.symbol,
            "bar_end_utc": a.bar_end_utc.isoformat(),
            "score": a.anomaly_score,
            "threshold": a.threshold,
            "quality_status": a.quality_status.value,
        }
        for a in engine.recent_alerts
    ]

    non_alerts_data = []
    for sym, bars in engine.recent_bars.items():
        for b in bars:
            non_alerts_data.append({
                "bar_id": f"bar_{sym}_{int(b.bar_end_utc.timestamp())}",
                "symbol": sym,
                "bar_end_utc": b.bar_end_utc.isoformat(),
                "score": 0.05,
                "threshold": 0.5,
                "quality_status": b.quality_status.value,
            })

    if alerts_data or non_alerts_data:
        queue = store.enqueue_batch(
            alerts=alerts_data,
            non_alerts=non_alerts_data,
            alert_ratio=0.5,
            dual_review_ratio=0.3,
            reviewers=["reviewer_1", "reviewer_2", "lead_analyst"],
            seed=42,
        )
        print(f"[OK] Enqueued {len(queue)} mixed items into the Blind Review Journal queue.")

    await engine.stop()


def main() -> None:
    asyncio.run(replay_and_populate_queue())


if __name__ == "__main__":
    main()
