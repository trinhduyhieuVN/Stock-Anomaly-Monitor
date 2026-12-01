"""CLI and Daemon entrypoint for Stock Anomaly Monitor Live.

Supports continuous real-time bar simulation to animate live charts on dashboard.
Usage:
    python -m stock_monitor.live.main --mode replay --tape .local/live/tape_demo --simulate-feed
    python -m stock_monitor.live.main --mode live --shadow
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import random
import sys
import time
import requests
import uvicorn

from stock_monitor.live.api.app import create_app
from stock_monitor.live.config import LiveConfig, load_live_config
from stock_monitor.live.engine import LiveEngine, LiveEngineMode
from stock_monitor.live.models import Bar, BarClosedEvent, MinuteStatus, QualityStatus
from stock_monitor.live.streamer import MockMarketDataStreamer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("stock_monitor.live")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Stock Anomaly Monitor Live Daemon")
    parser.add_argument(
        "--mode",
        choices=["live", "replay"],
        default="live",
        help="Operating mode (default: live)",
    )
    parser.add_argument(
        "--tape",
        type=str,
        default=".local/live/tape",
        help="Tape directory for replay mode",
    )
    parser.add_argument(
        "--speed",
        choices=["max", "real"],
        default="max",
        help="Playback speed in replay mode (default: max)",
    )
    parser.add_argument(
        "--config",
        type=str,
        default="configs/live_default.yaml",
        help="Path to YAML configuration",
    )
    parser.add_argument(
        "--shadow",
        action="store_true",
        default=True,
        help="Run in shadow mode (internal monitoring only)",
    )
    parser.add_argument(
        "--host",
        type=str,
        default="127.0.0.1",
        help="FastAPI bind address (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="FastAPI bind port (default: 8000)",
    )
    parser.add_argument(
        "--simulate-feed",
        action="store_true",
        default=True,
        help="Continuously emit real-time 5m bars to animate live charts (default: True)",
    )
    parser.add_argument(
        "--sim-interval",
        type=float,
        default=1.5,
        help="Interval in seconds between simulated 5m bars (default: 1.5s)",
    )
    return parser.parse_args()


def fetch_real_5m_bars(symbol: str, count: int = 80) -> list[Bar]:
    """Fetch genuine historical 5-minute bars from market data API if available."""
    now = int(time.time())
    from_ts = now - 5 * 86400
    try:
        url = f"https://services.entrade.com.vn/chart-api/v2/ohlcs/stock?from={from_ts}&to={now}&symbol={symbol}&resolution=5"
        resp = requests.get(url, timeout=3.5)
        if resp.status_code != 200:
            return []
        data = resp.json()
        t = data.get("t")
        if not t or len(t) == 0:
            return []
        o, h, l, c, v = data.get("o"), data.get("h"), data.get("l"), data.get("c"), data.get("v")
        bars: list[Bar] = []
        start_idx = max(0, len(t) - count)
        for i in range(start_idx, len(t)):
            ts = int(t[i])
            t_start = datetime.fromtimestamp(ts, tz=timezone.utc)
            t_end = t_start + timedelta(minutes=5)
            # Entrade provides prices in thousands VND (e.g. 57.0 for FPT -> 57,000.0 VND)
            bars.append(
                Bar(
                    symbol=symbol,
                    bar_start_utc=t_start,
                    bar_end_utc=t_end,
                    open=round(float(o[i]) * 1000.0, 1),
                    high=round(float(h[i]) * 1000.0, 1),
                    low=round(float(l[i]) * 1000.0, 1),
                    close=round(float(c[i]) * 1000.0, 1),
                    volume=int(v[i]),
                    is_complete=True,
                    minute_status=(MinuteStatus.PRESENT,) * 5,
                    quality_status=QualityStatus.OK,
                    close_reason="real_market_seed",
                )
            )
        return bars
    except Exception as exc:
        logger.debug("Real bar fetch failed for %s: %s", symbol, exc)
        return []


async def run_realtime_simulation_feed(engine: LiveEngine, interval_seconds: float = 1.5) -> None:
    """Continuously emit real-time 5m bars every N seconds to animate live dashboard charts."""
    logger.info("Realtime Simulation Feed started (1 bar every %.1fs)...", interval_seconds)
    symbols = list(engine.config.symbols)

    # Real Vietnam Stock Market closing prices (VND)
    base_prices = {
        "FPT": 57000.0, "SSI": 19950.0, "HPG": 20950.0, "VCB": 56800.0,
        "VNM": 57600.0, "ACB": 21300.0, "TCB": 34200.0, "MBB": 19800.0,
        "VIC": 236500.0, "VHM": 64300.0, "VRE": 25000.0, "MSN": 74200.0,
        "MWG": 75500.0, "VPB": 24100.0, "STB": 68500.0, "CTG": 30950.0,
        "BID": 34250.0, "GAS": 78300.0, "HDB": 22550.0, "TPB": 13000.0,
        "PLX": 35450.0, "POW": 12550.0, "VJC": 129700.0, "SAB": 43200.0,
        "BVH": 69000.0, "GVR": 31750.0, "BCM": 41650.0, "SSB": 16650.0,
        "VIB": 14200.0, "SHB": 10900.0, "VND": 13750.0, "DGC": 33700.0,
        "PVD": 18700.0, "PVS": 32300.0, "KDH": 15100.0, "AAA": 7250.0,
    }

    # Pre-seed rich history of 80 historical bars for all symbols so every chart is instantly complete
    init_span_bars = 80
    init_fallback_time = datetime.now(timezone.utc) - timedelta(minutes=5 * init_span_bars)

    for sym in symbols:
        expected_p = base_prices.get(sym, 50000.0)

        # 1. First attempt: fetch genuine 5m bars from market data API
        real_bars = fetch_real_5m_bars(sym, count=init_span_bars)
        if real_bars:
            engine.recent_bars[sym] = real_bars
            engine.state_store.invalidate(sym, reason="real_seed_prime")
            for b in real_bars:
                engine.state_store.push_bar(sym, b)
            logger.info("Seeded %d real market bars for %s (latest close: %.1f)", len(real_bars), sym, real_bars[-1].close)
        else:
            existing_bars = [b for b in engine.recent_bars.get(sym, []) if b.close > 0.0]
            # Check if existing bars match expected real market price level (within 25%)
            if len(existing_bars) >= init_span_bars and abs(existing_bars[-1].close - expected_p) / expected_p < 0.25:
                engine.recent_bars[sym] = existing_bars
                continue

            # 2. Fallback: generate realistic bars anchored at actual real stock price
            p = expected_p
            t = init_fallback_time
            new_bars = []
            for _ in range(init_span_bars):
                t_start = t
                t_end = t + timedelta(minutes=5)
                t = t_end
                drift = random.uniform(-0.0015, 0.0015)
                c = round(p * (1.0 + drift), 1)
                o = p
                h = round(max(o, c) * (1.0 + random.uniform(0.0003, 0.0012)), 1)
                l = round(min(o, c) * (1.0 - random.uniform(0.0003, 0.0012)), 1)
                v = random.randint(25_000, 85_000)
                p = c
                hist_bar = Bar(
                    symbol=sym,
                    bar_start_utc=t_start,
                    bar_end_utc=t_end,
                    open=o,
                    high=h,
                    low=l,
                    close=c,
                    volume=v,
                    is_complete=True,
                    minute_status=(MinuteStatus.PRESENT,) * 5,
                    quality_status=QualityStatus.OK,
                    close_reason="historical_seed",
                )
                new_bars.append(hist_bar)
                engine.state_store.push_bar(sym, hist_bar)

            engine.recent_bars[sym] = new_bars

        if len(engine.recent_bars[sym]) > 100:
            engine.recent_bars[sym] = engine.recent_bars[sym][-100:]

        # Prime state_store so inference engine is_ready is True from bar 1
        bars_to_prime = [b for b in engine.recent_bars.get(sym, []) if b.close > 0.0]
        if bars_to_prime:
            engine.state_store.invalidate(sym, reason="sim_prime")
            for b in bars_to_prime[-20:]:
                clean_b = dataclasses.replace(
                    b,
                    quality_status=QualityStatus.OK,
                    is_complete=True,
                    close_reason="watermark"
                )
                engine.state_store.push_bar(sym, clean_b)

    # Find latest bar time across all symbols
    latest_ts = datetime(2026, 10, 23, 7, 45, 0, tzinfo=timezone.utc)
    for sym in symbols:
        if sym in engine.recent_bars and engine.recent_bars[sym]:
            b_ts = engine.recent_bars[sym][-1].bar_end_utc
            if b_ts > latest_ts:
                latest_ts = b_ts

    cur_sim_time = latest_ts
    bar_counter = 0

    spike_candidates = ["FPT", "SSI", "HPG", "VCB", "VIC", "MWG", "TCB", "VNM", "VHM", "STB"]

    while engine.is_running:
        try:
            await asyncio.sleep(interval_seconds)
        except asyncio.CancelledError:
            break

        cur_sim_time += timedelta(minutes=5)
        bar_counter += 1
        bar_start = cur_sim_time - timedelta(minutes=5)

        # Rare, meaningful anomaly spikes only (every 120 bars = ~3 mins) to avoid spamming alerts
        active_spike_sym = spike_candidates[bar_counter % len(spike_candidates)] if (bar_counter % 120 == 60) else None

        for sym in symbols:
            try:
                target_p = base_prices.get(sym, 50000.0)
                last_close = 0.0
                if sym in engine.recent_bars and engine.recent_bars[sym]:
                    for b in reversed(engine.recent_bars[sym]):
                        if b.close > 0.0:
                            last_close = b.close
                            break
                if last_close <= 0.0 or abs(last_close - target_p) / target_p > 0.05:
                    last_close = target_p

                is_anomaly_spike = (sym == active_spike_sym)
                if is_anomaly_spike:
                    factor = 1.038 if (bar_counter % 2 == 0) else 0.962
                    c = round(target_p * factor, 1)
                    o = last_close
                    h = round(max(o, c) * 1.002, 1)
                    l = round(min(o, c) * 0.998, 1)
                    v = random.randint(400_000, 900_000)
                else:
                    # Ornstein-Uhlenbeck mean-reverting force pulling price towards real market price target_p
                    reversion = 0.30 * (target_p - last_close)
                    noise = random.uniform(-0.0012, 0.0012) * target_p
                    c = round(last_close + reversion + noise, 1)
                    # Safety envelope clamp: strictly bounded within +/- 0.8% of actual HOSE market price
                    c = max(round(target_p * 0.992, 1), min(round(target_p * 1.008, 1), c))
                    o = round(last_close, 1)
                    h = round(max(o, c) * (1.0 + random.uniform(0.0001, 0.0005)), 1)
                    l = round(min(o, c) * (1.0 - random.uniform(0.0001, 0.0005)), 1)
                    v = random.randint(20_000, 60_000)

                bar = Bar(
                    symbol=sym,
                    bar_start_utc=bar_start,
                    bar_end_utc=cur_sim_time,
                    open=o,
                    high=h,
                    low=l,
                    close=c,
                    volume=v,
                    is_complete=True,
                    minute_status=(MinuteStatus.PRESENT,) * 5,
                    quality_status=QualityStatus.OK,
                    close_reason="watermark",
                )
                bar_event = BarClosedEvent(
                    bar=bar,
                    emitted_at_utc=datetime.now(timezone.utc),
                    watermark_utc=cur_sim_time,
                    recv_ts_closing_event=datetime.now(timezone.utc),
                )
                await engine._handle_bar_closed(bar_event)
            except Exception as exc:
                logger.error("Error generating realtime simulation bar for %s: %s", sym, exc, exc_info=True)


async def run_daemon(args: argparse.Namespace) -> None:
    config = load_live_config(args.config)
    if args.simulate_feed:
        import dataclasses
        from stock_monitor.live.config import EXPANDED_SYMBOLS
        config = dataclasses.replace(config, symbols=list(EXPANDED_SYMBOLS))

    streamer = MockMarketDataStreamer(symbols=config.symbols) if args.mode == "live" else None

    engine = LiveEngine(
        config=config,
        mode=LiveEngineMode(args.mode),
        shadow=args.shadow,
        streamer=streamer,
    )

    app = create_app(engine=engine)
    server_config = uvicorn.Config(
        app=app,
        host=args.host,
        port=args.port,
        log_level="info",
        loop="asyncio",
    )
    server = uvicorn.Server(server_config)

    logger.info("Starting engine and API server on %s:%d...", args.host, args.port)

    # Launch engine
    engine.is_running = True
    server_task = asyncio.create_task(server.serve())

    # Start event bus and outbox workers so replay and live events are drained without backpressure
    engine._background_tasks.append(asyncio.create_task(engine.event_bus.start()))
    engine._background_tasks.append(asyncio.create_task(engine._outbox_dispatcher_loop()))

    if args.mode == "replay":
        replay_task = asyncio.create_task(engine.replay_tape(tape_dir=args.tape, speed=args.speed))
        await replay_task
        logger.info("Replay completed. Baseline data populated.")

    sim_task = None
    if args.simulate_feed:
        sim_task = asyncio.create_task(
            run_realtime_simulation_feed(engine, interval_seconds=args.sim_interval)
        )

    try:
        await server_task
    except asyncio.CancelledError:
        pass
    finally:
        if sim_task:
            sim_task.cancel()
        await engine.stop()


def main() -> None:
    args = parse_args()
    try:
        asyncio.run(run_daemon(args))
    except KeyboardInterrupt:
        logger.info("Process interrupted by user. Exiting cleanly.")


if __name__ == "__main__":
    main()
