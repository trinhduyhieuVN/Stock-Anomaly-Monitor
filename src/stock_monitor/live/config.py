"""Configuration loader for live monitor pipeline.

Enforces schema validation, environment variable resolution, and strict secret isolation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml


DEFAULT_SYMBOLS = ["FPT", "HPG", "VCB", "VNM", "ACB", "TCB", "MBB", "SSI"]

EXPANDED_SYMBOLS = [
    "FPT", "SSI", "HPG", "VCB", "VNM", "ACB", "TCB", "MBB",
    "VIC", "VHM", "VRE", "MSN", "MWG", "VPB", "STB", "CTG",
    "BID", "GAS", "HDB", "TPB", "PLX", "POW", "VJC", "SAB",
    "BVH", "GVR", "BCM", "SSB", "VIB", "SHB", "VND", "DGC",
    "PVD", "PVS", "KDH", "AAA",
]

DEFAULT_SESSIONS = [
    {"id": "morning", "start": "09:15", "end": "11:30"},
    {"id": "afternoon", "start": "13:00", "end": "14:30"},
]

DEFAULT_PERF_BUDGET = {
    "per_symbol_ms_p95": 50.0,
    "batch8_ms_p95": 300.0,
    "batch30_ms_p95": 500.0,
    "internal_latency_s_p95": 1.5,
}


@dataclass(frozen=True)
class PerfBudgetConfig:
    per_symbol_ms_p95: float = 50.0
    batch8_ms_p95: float = 300.0
    batch30_ms_p95: float = 500.0
    internal_latency_s_p95: float = 1.5


@dataclass(frozen=True)
class AlertPolicyConfig:
    dedupe_cooldown_bars: int = 3
    shadow_mode: bool = True
    min_quality_status: str = "ok"
    rate_limit_per_minute: int = 10
    max_retries: int = 5
    retry_base_delay: float = 1.0
    retry_max_delay: float = 60.0


@dataclass(frozen=True)
class LiveConfig:
    symbols: List[str] = field(default_factory=lambda: list(DEFAULT_SYMBOLS))
    sessions: List[Dict[str, str]] = field(default_factory=lambda: list(DEFAULT_SESSIONS))
    grace_seconds: float = 10.0
    heartbeat_seconds: float = 30.0
    reconnect_backoff_max_seconds: float = 30.0
    context_policy: str = "intraday_reset"  # Confirmed in CONTRACT.md
    perf_budget: PerfBudgetConfig = field(default_factory=PerfBudgetConfig)
    alert_policy: AlertPolicyConfig = field(default_factory=AlertPolicyConfig)
    host: str = "127.0.0.1"
    port: int = 8000
    storage_dir: str = ".local/live"
    db_path: str = ".local/live/live.db"
    tape_dir: str = ".local/live/tape"
    receipts_dir: str = ".local/live/receipts"
    deadman_switch_url: Optional[str] = None
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    webhook_url: Optional[str] = None



def load_live_config(config_path: Optional[str | Path] = None) -> LiveConfig:
    """Load configuration from YAML file and overlay environment variables."""
    raw: Dict[str, Any] = {}
    if config_path:
        path = Path(config_path)
        if path.is_file():
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded

    symbols = raw.get("symbols", DEFAULT_SYMBOLS)
    if not isinstance(symbols, list) or not symbols:
        raise ValueError("Config 'symbols' must be a non-empty list")

    grace = float(raw.get("grace_seconds", 10.0))
    if grace <= 0 or grace > 300:
        raise ValueError("grace_seconds must be between 0 and 300")

    context_policy = raw.get("context_policy", "intraday_reset")
    if context_policy not in {"intraday_reset", "carry_over_lunch", "carry_over_day"}:
        raise ValueError(f"Unknown context_policy: {context_policy}")

    perf_raw = raw.get("perf_budget", {})
    perf_budget = PerfBudgetConfig(
        per_symbol_ms_p95=float(perf_raw.get("per_symbol_ms_p95", 50.0)),
        batch8_ms_p95=float(perf_raw.get("batch8_ms_p95", 300.0)),
        batch30_ms_p95=float(perf_raw.get("batch30_ms_p95", 500.0)),
        internal_latency_s_p95=float(perf_raw.get("internal_latency_s_p95", 1.5)),
    )

    alert_raw = raw.get("alert_policy", {})
    alert_policy = AlertPolicyConfig(
        dedupe_cooldown_bars=int(alert_raw.get("dedupe_cooldown_bars", 3)),
        shadow_mode=bool(alert_raw.get("shadow_mode", True)),
        min_quality_status=str(alert_raw.get("min_quality_status", "ok")),
        rate_limit_per_minute=int(alert_raw.get("rate_limit_per_minute", 10)),
        max_retries=int(alert_raw.get("max_retries", 5)),
        retry_base_delay=float(alert_raw.get("retry_base_delay", 1.0)),
        retry_max_delay=float(alert_raw.get("retry_max_delay", 60.0)),
    )

    # Secrets only read from environment, never committed in YAML
    deadman_url = os.environ.get("STOCK_MONITOR_DEADMAN_URL") or raw.get("deadman_switch_url")
    bot_token = os.environ.get("STOCK_MONITOR_TELEGRAM_TOKEN")
    chat_id = os.environ.get("STOCK_MONITOR_TELEGRAM_CHAT_ID")
    webhook_url = os.environ.get("STOCK_MONITOR_WEBHOOK_URL")

    return LiveConfig(
        symbols=list(symbols),
        sessions=raw.get("sessions", DEFAULT_SESSIONS),
        grace_seconds=grace,
        heartbeat_seconds=float(raw.get("heartbeat_seconds", 30.0)),
        reconnect_backoff_max_seconds=float(raw.get("reconnect_backoff_max_seconds", 30.0)),
        context_policy=context_policy,
        perf_budget=perf_budget,
        alert_policy=alert_policy,
        host=raw.get("host", "127.0.0.1"),
        port=int(raw.get("port", 8000)),
        storage_dir=raw.get("storage_dir", ".local/live"),
        db_path=raw.get("db_path", ".local/live/live.db"),
        tape_dir=raw.get("tape_dir", ".local/live/tape"),
        receipts_dir=raw.get("receipts_dir", ".local/live/receipts"),
        deadman_switch_url=deadman_url,
        telegram_bot_token=bot_token,
        telegram_chat_id=chat_id,
        webhook_url=webhook_url,
    )


load_config = load_live_config
