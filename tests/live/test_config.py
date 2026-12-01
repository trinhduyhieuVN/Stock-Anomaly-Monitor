"""Tests verifying configuration loading, schema validation, and secret isolation."""
from pathlib import Path
import shutil
import uuid
import pytest

from stock_monitor.live.config import LiveConfig, load_live_config


def test_default_config_loading():
    config = load_live_config()
    assert isinstance(config, LiveConfig)
    assert len(config.symbols) == 8
    assert "FPT" in config.symbols
    assert config.grace_seconds == 10.0
    assert config.context_policy == "intraday_reset"
    assert config.host == "127.0.0.1"
    # Secrets default to None without crashing
    assert config.telegram_bot_token is None
    assert config.deadman_switch_url is None


def test_load_from_live_default_yaml():
    root = Path(__file__).resolve().parent.parent.parent
    yaml_path = root / "configs/live_default.yaml"
    assert yaml_path.is_file()

    config = load_live_config(yaml_path)
    assert config.symbols == ["FPT", "HPG", "VCB", "VNM", "ACB", "TCB", "MBB", "SSI"]
    assert len(config.sessions) == 2
    assert config.sessions[0]["id"] == "morning"
    assert config.sessions[0]["start"] == "09:15"
    assert config.sessions[0]["end"] == "11:30"
    assert config.sessions[1]["id"] == "afternoon"
    assert config.sessions[1]["start"] == "13:00"
    assert config.sessions[1]["end"] == "14:30"
    assert config.perf_budget.per_symbol_ms_p95 == 50.0
    assert config.perf_budget.batch8_ms_p95 == 300.0


def test_secret_overlay_from_environment(monkeypatch):
    monkeypatch.setenv("STOCK_MONITOR_TELEGRAM_TOKEN", "mock_bot_token_xyz")
    monkeypatch.setenv("STOCK_MONITOR_TELEGRAM_CHAT_ID", "123456789")
    monkeypatch.setenv("STOCK_MONITOR_DEADMAN_URL", "https://hc-ping.com/mock-uuid")

    config = load_live_config()
    assert config.telegram_bot_token == "mock_bot_token_xyz"
    assert config.telegram_chat_id == "123456789"
    assert config.deadman_switch_url == "https://hc-ping.com/mock-uuid"


def test_invalid_config_validation():
    test_dir = Path(__file__).resolve().parent.parent.parent / ".local/test_tmp" / uuid.uuid4().hex
    test_dir.mkdir(parents=True, exist_ok=True)
    try:
        bad_yaml = test_dir / "bad.yaml"

        # Empty symbols
        bad_yaml.write_text("symbols: []\n", encoding="utf-8")
        with pytest.raises(ValueError, match="non-empty list"):
            load_live_config(bad_yaml)

        # Negative grace
        bad_yaml.write_text("symbols: ['FPT']\ngrace_seconds: -5\n", encoding="utf-8")
        with pytest.raises(ValueError, match="grace_seconds must be between 0 and 300"):
            load_live_config(bad_yaml)

        # Invalid context policy
        bad_yaml.write_text("symbols: ['FPT']\ncontext_policy: 'random_policy'\n", encoding="utf-8")
        with pytest.raises(ValueError, match="Unknown context_policy"):
            load_live_config(bad_yaml)
    finally:
        shutil.rmtree(test_dir, ignore_errors=True)
