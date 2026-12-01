"""Modular live engine orchestrating streaming, aggregation, state, inference, alerts, and outbox.

Following CONTRACT.md and Architecture v2:
- Single-process modular monolith.
- Event-driven: Streamer -> TapeWriter -> Aggregator -> StateStore -> EventBus -> Inference -> AlertPolicy -> Outbox.
- Replay mode with --speed max for fully deterministic regression tests.
- SessionScheduler controls execution phases (continuous morning/afternoon, idle during lunch/night).
- Structured JSON logging with trace_id propagation.
- Graceful shutdown flushing tape, outbox, and SQLite connections.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import json
import logging
from pathlib import Path
import signal
import sys
import time
from typing import Any, Dict, List, Optional, Sequence

from stock_monitor.live.aggregator import EventTimeBarAggregator
from stock_monitor.live.alert_policy import AlertPolicy
from stock_monitor.live.artifacts import FrozenArtifacts
from stock_monitor.live.config import LiveConfig, load_live_config
from stock_monitor.live.event_bus import EventBus
from stock_monitor.live.features import get_slot_for_bar
from stock_monitor.live.inference_torch import PersistentTorchInferenceEngine
from stock_monitor.live.interfaces import (
    AlertNotifier,
    Clock,
    InferenceEngine,
    MarketDataStreamer,
    StateStore,
    SystemClock,
    TradingCalendar,
)
from stock_monitor.live.models import (
    Alert,
    Bar,
    BarClosedEvent,
    QualityStatus,
    RawEvent,
    ScoreResult,
)
from stock_monitor.live.notifier import TelegramAlertNotifier
from stock_monitor.live.outbox import OutboxStore
from stock_monitor.live.review_store import ReviewStore
from stock_monitor.live.scheduler import SessionPhase, SessionScheduler
from stock_monitor.live.shadow_logger import ShadowLogger
from stock_monitor.live.state_store import MemoryStateStore
from stock_monitor.live.streamer import MockMarketDataStreamer, TapeReplayStreamer
from stock_monitor.live.tape import TapeReader, TapeWriter
from stock_monitor.live.trading_calendar import VnTradingCalendar

logger = logging.getLogger("stock_monitor.live.engine")

REQUIRED_WINDOW_LENGTHS = {
    "FPT": 13,
    "HPG": 13,
    "VCB": 13,
    "VNM": 7,
    "ACB": 7,
    "TCB": 7,
    "MBB": 7,
    "SSI": 7,
}
# Expanded market leaders universe (lookback 7 bars = 6 history steps + 1 base bar)
for _s in [
    "VIC", "VHM", "VRE", "MSN", "MWG", "VPB", "STB", "CTG",
    "BID", "GAS", "HDB", "TPB", "PLX", "POW", "VJC", "SAB",
    "BVH", "GVR", "BCM", "SSB", "VIB", "SHB", "VND", "DGC",
    "PVD", "PVS", "KDH",
]:
    REQUIRED_WINDOW_LENGTHS[_s] = 7


class LiveEngineMode(str, Enum):
    LIVE = "live"
    REPLAY = "replay"


@dataclass
class EngineMetrics:
    provider_lag_seconds: float = 0.0
    internal_latency_seconds: float = 0.0
    inference_ms: float = 0.0
    clock_skew_seconds: float = 0.0
    reconnect_total: int = 0
    queue_depth: int = 0
    bars_closed_total: Dict[str, int] = field(default_factory=lambda: {
        "ok": 0,
        "insufficient_data": 0,
        "stale_feed": 0,
        "halted": 0,
    })
    gap_total: Dict[str, int] = field(default_factory=lambda: {
        "missing": 0,
        "late_arrival": 0,
    })
    alerts_total: Dict[str, int] = field(default_factory=lambda: {
        "created": 0,
        "sent": 0,
        "suppressed": 0,
        "dead_letter": 0,
    })


class LiveEngine:
    """Core coordinating engine for live anomaly detection and replay."""

    def __init__(
        self,
        config: Optional[LiveConfig] = None,
        clock: Optional[Clock] = None,
        mode: LiveEngineMode | str = LiveEngineMode.LIVE,
        shadow: bool = True,
        streamer: Optional[MarketDataStreamer] = None,
        tape_writer: Optional[TapeWriter] = None,
        aggregator: Optional[EventTimeBarAggregator] = None,
        state_store: Optional[StateStore] = None,
        event_bus: Optional[EventBus] = None,
        artifacts: Optional[FrozenArtifacts] = None,
        inference_engine: Optional[InferenceEngine] = None,
        alert_policy: Optional[AlertPolicy] = None,
        outbox: Optional[OutboxStore] = None,
        notifier: Optional[AlertNotifier] = None,
        calendar: Optional[TradingCalendar] = None,
        scheduler: Optional[SessionScheduler] = None,
        shadow_logger: Optional[ShadowLogger] = None,
        review_store: Optional[ReviewStore] = None,
    ) -> None:
        self.config = config or load_live_config()
        self.clock = clock or SystemClock()
        self.mode = LiveEngineMode(mode)
        self.shadow = shadow
        self.start_time_utc = self.clock.now_utc()

        # Observability & Metrics
        self.metrics = EngineMetrics()
        self.is_running = False
        self._shutdown_event = asyncio.Event()
        self._background_tasks: List[asyncio.Task] = []

        # Components initialization
        self.calendar = calendar or VnTradingCalendar()
        self.scheduler = scheduler or SessionScheduler(self.calendar, self.clock)
        self.event_bus = event_bus or EventBus()

        self.streamer = streamer
        self.tape_writer = tape_writer
        if self.tape_writer is None and self.mode == LiveEngineMode.LIVE:
            self.tape_writer = TapeWriter(base_dir=self.config.tape_dir, source="feed", clock=self.clock)

        self.aggregator = aggregator or EventTimeBarAggregator(
            calendar=self.calendar,
            grace_seconds=self.config.grace_seconds,
            clock=self.clock,
            symbols=self.config.symbols,
        )

        self.state_store = state_store or MemoryStateStore(
            config=self.config,
            custom_window_lengths=REQUIRED_WINDOW_LENGTHS,
        )

        self.artifacts = artifacts
        if self.artifacts is None:
            try:
                self.artifacts = FrozenArtifacts.load()
            except Exception as exc:
                logger.warning("Could not auto-load artifacts: %s", exc)

        if inference_engine is not None:
            self.inference_engine = inference_engine
        elif self.artifacts is not None:
            self.inference_engine = PersistentTorchInferenceEngine(
                artifacts=self.artifacts,
                num_threads=1,
            )
        else:
            self.inference_engine = None

        self.alert_policy = alert_policy or AlertPolicy(
            config=self.config.alert_policy,
            clock=self.clock,
        )

        self.outbox = outbox or OutboxStore(
            db_path=self.config.db_path,
            max_retries=self.config.alert_policy.max_retries,
            base_delay=self.config.alert_policy.retry_base_delay,
            max_delay=self.config.alert_policy.retry_max_delay,
            clock=self.clock,
        )

        self.notifier = notifier or TelegramAlertNotifier(
            bot_token=self.config.telegram_bot_token,
            chat_id=self.config.telegram_chat_id,
        )

        self.recent_bars: Dict[str, List[Bar]] = {sym: [] for sym in self.config.symbols}
        self.recent_alerts: List[Alert] = []
        if self.outbox and hasattr(self.outbox, "db_path"):
            try:
                import sqlite3
                dbp = Path(self.outbox.db_path)
                if dbp.is_file():
                    conn = sqlite3.connect(str(dbp), timeout=5.0)
                    conn.row_factory = sqlite3.Row
                    cur = conn.execute(
                        "SELECT alert_id, symbol, bar_end_utc, status, payload_json FROM outbox ORDER BY bar_end_utc ASC"
                    )
                    for row in cur.fetchall():
                        pld = json.loads(row["payload_json"])
                        b_str = row["bar_end_utc"]
                        b_dt = datetime.fromisoformat(b_str) if isinstance(b_str, str) else b_str
                        alt = Alert(
                            alert_id=row["alert_id"],
                            symbol=row["symbol"],
                            bar_end_utc=b_dt,
                            anomaly_score=float(pld.get("anomaly_score", 0.0)),
                            threshold=float(pld.get("threshold", 0.0)),
                            anomaly_type=pld.get("anomaly_type", "point"),
                            model_version=pld.get("model_version", "20261014_v2_frozen"),
                            quality_status=QualityStatus.OK,
                            payload=pld,
                            created_at_utc=b_dt,
                            suppressed=(row["status"] == "suppressed"),
                            suppressed_reason="cooldown" if row["status"] == "suppressed" else None,
                        )
                        self.recent_alerts.append(alt)
                    if len(self.recent_alerts) > 100:
                        self.recent_alerts = self.recent_alerts[-100:]
                    conn.close()
                    logger.info("Pre-loaded %d recent alerts from outbox.", len(self.recent_alerts))
            except Exception as exc:
                logger.warning("Could not pre-load stored alerts: %s", exc)
        self._warned_deadman: bool = False
        self._eod_summary_sent_date: Optional[Any] = None

        self.shadow_logger = shadow_logger
        if self.shadow_logger is None:
            receipts_p = Path(self.config.receipts_dir) if hasattr(self.config, "receipts_dir") else Path(".local/live/receipts")
            self.shadow_logger = ShadowLogger(base_dir=receipts_p)

        self.review_store = review_store
        if self.review_store is None:
            rev_p = Path(self.config.db_path).parent / "review_journal.sqlite"
            self.review_store = ReviewStore(db_path=rev_p)


    def _setup_signal_handlers(self) -> None:
        """Register OS signal handlers for graceful shutdown."""
        loop = asyncio.get_running_loop()

        def _handle_signal(sig_name: str) -> None:
            logger.info("Received OS signal %s; triggering graceful shutdown...", sig_name)
            self._shutdown_event.set()

        if sys.platform != "win32":
            for sig in (signal.SIGINT, signal.SIGTERM):
                loop.add_signal_handler(sig, lambda s=sig: _handle_signal(s.name))
        else:
            # Windows signals
            try:
                signal.signal(signal.SIGINT, lambda s, f: _handle_signal("SIGINT"))
                signal.signal(signal.SIGBREAK, lambda s, f: _handle_signal("SIGBREAK"))
            except Exception as exc:
                logger.debug("Could not attach Windows signal handlers: %s", exc)

    async def process_event(self, event: RawEvent) -> List[BarClosedEvent]:
        """Ingest a single RawEvent through tape recording, aggregation, inference, and outbox."""
        t_start = time.perf_counter()

        # 1. Record raw tape in LIVE mode for deterministic replay capability
        if self.mode == LiveEngineMode.LIVE and self.tape_writer is not None:
            self.tape_writer.write_event(event)

        # 2. Event-time aggregation
        closed_events = self.aggregator.push_event(event)

        # 3. Handle each finalized bar
        for bar_event in closed_events:
            await self._handle_bar_closed(bar_event)

        self.metrics.internal_latency_seconds = time.perf_counter() - t_start
        return closed_events

    async def _handle_bar_closed(self, event: BarClosedEvent) -> None:
        """Handle finalized 5m bar with trace_id logging and causal inference."""
        bar = event.bar
        symbol = bar.symbol
        trace_id = f"bar_{symbol}_{int(bar.bar_end_utc.timestamp())}"

        log_record = {
            "trace_id": trace_id,
            "event": "bar_closed",
            "symbol": symbol,
            "bar_end_utc": bar.bar_end_utc.isoformat(),
            "quality": bar.quality_status.value,
            "close": bar.close,
            "volume": bar.volume,
            "close_reason": bar.close_reason,
        }
        logger.info(json.dumps(log_record))

        # Update metrics
        self.metrics.bars_closed_total[bar.quality_status.value] = (
            self.metrics.bars_closed_total.get(bar.quality_status.value, 0) + 1
        )
        now_utc = self.clock.now_utc()
        self.metrics.provider_lag_seconds = max(0.0, (now_utc - bar.bar_end_utc).total_seconds())

        # Cache recent bars for API (ignore 0-price deadline dummy bars)
        if bar.close > 0.0:
            if symbol not in self.recent_bars:
                self.recent_bars[symbol] = []
            self.recent_bars[symbol].append(bar)
            if len(self.recent_bars[symbol]) > 100:
                self.recent_bars[symbol].pop(0)

        # Publish to event bus
        await self.event_bus.publish(event)

        # Check if context was warm-started / ready before pushing
        # Remember: context_bars for scoring target bar T must be the bars strictly before T
        was_ready = self.state_store.is_ready(symbol)
        context_before_bar = self.state_store.get_context(symbol)

        # Push to state store (updates sliding window and handles intraday resets)
        self.state_store.push_bar(symbol, bar)

        # 4. Causal inference: Only score if state store had sufficient clean consecutive history
        score_res: Optional[ScoreResult] = None
        alert_obj: Optional[Alert] = None
        if was_ready and bar.quality_status == QualityStatus.OK and self.inference_engine is not None:
            t_inf_start = time.perf_counter()
            score_results = self.inference_engine.score([(symbol, context_before_bar, bar)])
            self.metrics.inference_ms = (time.perf_counter() - t_inf_start) * 1000.0

            if score_results:
                score_res = score_results[0]
                alert_obj = await self._handle_score_result(score_res, bar, context_before_bar, trace_id)

        # 5. Shadow Audit Logging: generate immutable cryptographic receipt
        if self.shadow_logger is not None:
            input_features = [b.close for b in context_before_bar] + [bar.close]
            alert_dict = None
            if alert_obj is not None:
                alert_dict = {
                    "alert_id": alert_obj.alert_id,
                    "suppressed": alert_obj.suppressed,
                    "suppressed_reason": alert_obj.suppressed_reason,
                    "type": alert_obj.anomaly_type,
                }
            self.shadow_logger.log(
                symbol=symbol,
                bar_end_utc=bar.bar_end_utc,
                recv_ts=event.recv_ts_closing_event or now_utc,
                provider=getattr(self.streamer, "source", "mock" if self.mode == LiveEngineMode.REPLAY else "feed"),
                manifest_hash=self.artifacts.manifest_hash if self.artifacts else "unknown",
                input_data=input_features,
                inference_ms=self.metrics.inference_ms,
                quality_status=bar.quality_status.value,
                score_result=score_res.to_dict() if score_res else None,
                alert_status=alert_dict,
            )

    async def _handle_score_result(
        self,
        score_res: ScoreResult,
        bar: Bar,
        context_bars: Sequence[Bar],
        trace_id: str,
    ) -> Optional[Alert]:
        """Evaluate inference score against alert policy and persist to Outbox."""
        await self.event_bus.publish(score_res)

        # Retrieve volume reference for slot
        vol_ref: Optional[float] = None
        if self.artifacts:
            slot = get_slot_for_bar(bar.bar_end_utc)
            vol_ref = self.artifacts.get_volume_reference(bar.symbol, slot)

        prev_bar = context_bars[-1] if context_bars else None
        alert = self.alert_policy.evaluate(
            score_result=score_res,
            bar=bar,
            prev_bar=prev_bar,
            volume_reference=vol_ref,
        )

        if alert is not None:
            enqueued = self.outbox.enqueue(alert)
            if enqueued:
                self.recent_alerts.append(alert)
                if len(self.recent_alerts) > 100:
                    self.recent_alerts.pop(0)

                status_metric = "suppressed" if alert.suppressed else "created"
                self.metrics.alerts_total[status_metric] = (
                    self.metrics.alerts_total.get(status_metric, 0) + 1
                )

                log_alert = {
                    "trace_id": trace_id,
                    "event": "alert_generated",
                    "alert_id": alert.alert_id,
                    "symbol": alert.symbol,
                    "score": alert.anomaly_score,
                    "threshold": alert.threshold,
                    "type": alert.anomaly_type,
                    "suppressed": alert.suppressed,
                    "suppressed_reason": alert.suppressed_reason,
                }
                logger.info(json.dumps(log_alert))
                await self.event_bus.publish(alert)

        return alert

    async def _outbox_dispatcher_loop(self) -> None:
        """Background loop dispatching pending alerts with backoff."""
        while self.is_running:
            try:
                processed = await self.outbox.dispatch_pending(self.notifier, now_utc=self.clock.now_utc())
                if processed > 0:
                    self.metrics.alerts_total["sent"] = (
                        self.metrics.alerts_total.get("sent", 0) + processed
                    )
            except Exception as exc:
                logger.error("Error in outbox dispatcher: %s", exc)

            try:
                await self.clock.sleep(1.0)
            except asyncio.CancelledError:
                break

    async def _aggregator_deadline_loop(self) -> None:
        """Background loop checking aggregator deadline timeouts for stale feeds."""
        while self.is_running:
            try:
                closed = self.aggregator.check_deadlines()
                for bar_event in closed:
                    await self._handle_bar_closed(bar_event)
            except Exception as exc:
                logger.error("Error in deadline loop: %s", exc)

            try:
                await self.clock.sleep(2.0)
            except asyncio.CancelledError:
                break

    async def _deadman_switch_loop(self) -> None:
        """Background loop sending heartbeats during trading hours and EOD summary."""
        while self.is_running:
            now_utc = self.clock.now_utc()
            now_ict = now_utc.astimezone(self.calendar.ict_tz if hasattr(self.calendar, "ict_tz") else timezone.utc)

            # 1. Heartbeat check
            if self.config.deadman_switch_url:
                if self.scheduler.is_continuous_session(now_utc):
                    try:
                        if hasattr(self.notifier, "http_client") and self.notifier.http_client is not None:
                            await self.notifier.http_client.post(
                                self.config.deadman_switch_url,
                                json={"status": "alive", "timestamp": now_utc.isoformat(), "mode": self.mode.value},
                                timeout=5.0,
                            )
                    except Exception as exc:
                        logger.warning("Dead-man switch heartbeat ping failed: %s", exc)
            else:
                if not self._warned_deadman:
                    logger.warning("Dead-man switch is disabled: STOCK_MONITOR_DEADMAN_URL not configured.")
                    self._warned_deadman = True

            # 2. EOD summary check after 15:05 ICT
            today = now_ict.date()
            if hasattr(now_ict, "hour") and (now_ict.hour > 15 or (now_ict.hour == 15 and now_ict.minute >= 5)):
                if self._eod_summary_sent_date != today and self.calendar.is_trading_day(today):
                    self._eod_summary_sent_date = today
                    bars_ok = self.metrics.bars_closed_total.get("ok", 0)
                    alerts = self.metrics.alerts_total.get("created", 0)
                    lag = self.metrics.provider_lag_seconds
                    summary_msg = (
                        f"📊 [TỔNG KẾT PHIÊN {today}] Đã đóng {bars_ok} nến. "
                        f"Phát hiện {alerts} cảnh báo. L_provider: {lag:.2f}s."
                    )
                    logger.info(summary_msg)

            try:
                await self.clock.sleep(min(60.0, self.config.heartbeat_seconds))
            except asyncio.CancelledError:
                break

    async def start(self) -> None:
        """Start the engine and run continuously."""
        self.is_running = True
        self._setup_signal_handlers()

        logger.info(
            "LiveEngine starting in %s mode (shadow=%s, context_policy=%s)...",
            self.mode.value, self.shadow, self.config.context_policy,
        )

        # Launch background workers
        self._background_tasks.append(asyncio.create_task(self.event_bus.start()))
        self._background_tasks.append(asyncio.create_task(self._outbox_dispatcher_loop()))
        if self.mode == LiveEngineMode.LIVE:
            self._background_tasks.append(asyncio.create_task(self._aggregator_deadline_loop()))
            self._background_tasks.append(asyncio.create_task(self._deadman_switch_loop()))

        # If live streamer attached, start streaming loop
        if self.streamer is not None and self.mode == LiveEngineMode.LIVE:
            try:
                await self.streamer.connect()
                async for event in self.streamer.stream():
                    if not self.is_running or self._shutdown_event.is_set():
                        break
                    await self.process_event(event)
            except asyncio.CancelledError:
                pass
            finally:
                await self.streamer.disconnect()

    async def stop(self) -> None:
        """Gracefully shutdown the engine, flushing tape, outbox, and SQLite."""
        if not self.is_running:
            return
        logger.info("LiveEngine stopping gracefully...")
        self.is_running = False
        self._shutdown_event.set()

        # Cancel background tasks
        for task in self._background_tasks:
            task.cancel()
        if self._background_tasks:
            await asyncio.gather(*self._background_tasks, return_exceptions=True)
        self._background_tasks.clear()

        # Flush tape writer
        if self.tape_writer is not None:
            self.tape_writer.flush()
            self.tape_writer.close()

        # Close shadow logger
        if self.shadow_logger is not None:
            self.shadow_logger.close()

        # Flush outbox items one final round
        try:
            await self.outbox.dispatch_pending(self.notifier, now_utc=self.clock.now_utc())
        except Exception as exc:
            logger.debug("Final outbox flush error: %s", exc)

        logger.info("LiveEngine shutdown complete.")

    async def replay_tape(self, tape_dir: Path | str, speed: str = "max") -> int:
        """Replay recorded market events deterministically without wall-clock sleep."""
        records = TapeReader.read_all_from_directory(tape_dir)
        total_events = 0

        for record in records:
            payload = dict(record.payload)
            symbol = payload.get("symbol") or payload.get("ticker", "FPT")
            event_ts = datetime.fromisoformat(record.event_ts_utc)
            recv_ts = datetime.fromisoformat(record.recv_ts_utc)

            event = RawEvent(
                symbol=symbol,
                event_time_utc=event_ts,
                recv_time_utc=recv_ts,
                source=record.source,
                seq=record.seq,
                payload=payload,
            )
            # Advance engine clock to event/recv time in replay mode
            if hasattr(self.clock, "set_time"):
                self.clock.set_time(event_ts)
            await self.process_event(event)
            total_events += 1

        # Final check deadlines to drain any remaining bars
        if hasattr(self.clock, "advance"):
            self.clock.advance(self.config.grace_seconds + 300.0)
        final_closed = self.aggregator.check_deadlines()
        for bar_event in final_closed:
            await self._handle_bar_closed(bar_event)

        return total_events

    def check_readiness(self) -> Dict[str, Any]:
        """Evaluate readiness status for Kubernetes /ready endpoint."""
        now_utc = self.clock.now_utc()
        phase = self.scheduler.phase_at(now_utc)
        is_trading = self.scheduler.is_continuous_session(now_utc)

        # If outside continuous trading hours or holiday, system is idle_ok
        if not is_trading:
            return {
                "ready": True,
                "idle_ok": True,
                "phase": phase.value,
                "message": "Outside active continuous trading session",
            }

        # During continuous session, check dependencies
        artifacts_ok = self.artifacts is not None
        ready_symbols = [sym for sym in self.config.symbols if self.state_store.is_ready(sym)]

        is_ready = artifacts_ok and len(ready_symbols) > 0
        return {
            "ready": is_ready,
            "idle_ok": False,
            "phase": phase.value,
            "artifacts_loaded": artifacts_ok,
            "ready_symbols": ready_symbols,
            "total_symbols": len(self.config.symbols),
        }

    def get_metrics_prometheus(self) -> str:
        """Format metrics in standard Prometheus exposition format."""
        lines = [
            "# HELP stock_monitor_provider_lag_seconds Current provider lag in seconds",
            "# TYPE stock_monitor_provider_lag_seconds gauge",
            f"stock_monitor_provider_lag_seconds {self.metrics.provider_lag_seconds:.4f}",
            "",
            "# HELP stock_monitor_internal_latency_seconds Internal event-to-score latency in seconds",
            "# TYPE stock_monitor_internal_latency_seconds gauge",
            f"stock_monitor_internal_latency_seconds {self.metrics.internal_latency_seconds:.4f}",
            "",
            "# HELP stock_monitor_inference_ms PyTorch inference time in milliseconds",
            "# TYPE stock_monitor_inference_ms gauge",
            f"stock_monitor_inference_ms {self.metrics.inference_ms:.2f}",
            "",
            "# HELP stock_monitor_queue_depth In-flight queue depth",
            "# TYPE stock_monitor_queue_depth gauge",
            f"stock_monitor_queue_depth {self.metrics.queue_depth}",
            "",
            "# HELP stock_monitor_reconnect_total Total reconnect attempts",
            "# TYPE stock_monitor_reconnect_total counter",
            f"stock_monitor_reconnect_total {self.metrics.reconnect_total}",
            "",
            "# HELP stock_monitor_clock_skew_seconds Clock skew between server and feed",
            "# TYPE stock_monitor_clock_skew_seconds gauge",
            f"stock_monitor_clock_skew_seconds {self.metrics.clock_skew_seconds:.4f}",
            "",
            "# HELP stock_monitor_bars_closed_total Total closed 5m bars by quality status",
            "# TYPE stock_monitor_bars_closed_total counter",
        ]
        for qual, count in self.metrics.bars_closed_total.items():
            lines.append(f'stock_monitor_bars_closed_total{{quality="{qual}"}} {count}')

        lines.extend([
            "",
            "# HELP stock_monitor_gap_total Total gaps detected",
            "# TYPE stock_monitor_gap_total counter",
        ])
        for reason, count in self.metrics.gap_total.items():
            lines.append(f'stock_monitor_gap_total{{reason="{reason}"}} {count}')

        lines.extend([
            "",
            "# HELP stock_monitor_alerts_total Total alerts by status",
            "# TYPE stock_monitor_alerts_total counter",
        ])
        for status, count in self.metrics.alerts_total.items():
            lines.append(f'stock_monitor_alerts_total{{status="{status}"}} {count}')

        lines.append("")
        return "\n".join(lines)
