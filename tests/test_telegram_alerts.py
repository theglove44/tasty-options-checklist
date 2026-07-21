import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tasty.telegram_alerts import (
    ALERT_LOSS_THRESHOLD,
    NEW_POSITION_ALERT,
    PROFIT_TIERS,
    TelegramConfig,
    TelegramConfigError,
    _is_already_alerted,
    _load_state,
    _save_state,
    evaluate_alerts,
    reset_alert_state,
    send_trade_alerts,
)


def test_config_from_env_missing_token(monkeypatch):
    monkeypatch.setattr("tasty.telegram_alerts.load_dotenv", lambda: None)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    with pytest.raises(TelegramConfigError):
        TelegramConfig.from_env()


def test_config_from_env_missing_chat_id(monkeypatch):
    monkeypatch.setattr("tasty.telegram_alerts.load_dotenv", lambda: None)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    with pytest.raises(TelegramConfigError):
        TelegramConfig.from_env()


def test_config_from_env_defaults(monkeypatch):
    monkeypatch.setattr("tasty.telegram_alerts.load_dotenv", lambda: None)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
    cfg = TelegramConfig.from_env()
    assert cfg.bot_token == "token"
    assert cfg.chat_id == "12345"
    assert cfg.cooldown_hours == 4.0


def test_config_cooldown_override(monkeypatch):
    monkeypatch.setattr("tasty.telegram_alerts.load_dotenv", lambda: None)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "12345")
    monkeypatch.setenv("TELEGRAM_ALERT_COOLDOWN_HOURS", "1.5")
    cfg = TelegramConfig.from_env()
    assert cfg.cooldown_hours == 1.5


def test_evaluate_alerts_empty():
    assert evaluate_alerts([]) == []


def test_evaluate_alerts_thresholds():
    rows = [
        {"symbol": "A", "pnl_pct": 0.6},
        {"symbol": "B", "pnl_pct": -1.0},
        {"symbol": "C", "pnl_pct": 0.3},
        {"symbol": "D", "pnl_pct": -0.5},
    ]
    alerts = evaluate_alerts(rows)
    symbols = {row["symbol"] for row, _ in alerts}
    assert symbols == {"A", "B", "C"}
    types = {alert_type for _, alert_type in alerts}
    assert "MAX LOSS" in types
    assert any(t.startswith("PROFIT +") for t in types)
    # 0.6 crosses +10/+25/+40/+50, 0.3 crosses +10, -1.0 is max loss.
    profit_alerts = {t for _, t in alerts if t.startswith("PROFIT +")}
    assert profit_alerts == {"PROFIT +10%", "PROFIT +25%", "PROFIT +40%", "PROFIT +50%"}


def test_evaluate_alerts_new_position():
    from datetime import datetime, timezone

    new_row = {
        "symbol": "SPY",
        "pnl_pct": 0.05,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    old_row = {
        "symbol": "QQQ",
        "pnl_pct": 0.05,
        "created_at": "2026-07-20T14:30:00+00:00",
    }
    alerts = evaluate_alerts([new_row, old_row])
    types_by_symbol = {row["symbol"]: t for row, t in alerts}
    assert types_by_symbol.get("SPY") == NEW_POSITION_ALERT
    assert "QQQ" not in types_by_symbol


def test_is_already_alerted_respects_cooldown():
    now = datetime.now(timezone.utc)
    state = {"KEY": {"MAX LOSS": now.isoformat()}}
    assert _is_already_alerted(state, "KEY", "MAX LOSS", 4.0) is True
    assert _is_already_alerted(state, "KEY", "PROFIT TARGET", 4.0) is False
    assert _is_already_alerted(state, "OTHER", "MAX LOSS", 4.0) is False


def test_is_already_alerted_expired():
    old = datetime.now(timezone.utc) - timedelta(hours=5)
    state = {"KEY": {"MAX LOSS": old.isoformat()}}
    assert _is_already_alerted(state, "KEY", "MAX LOSS", 4.0) is False


def test_send_trade_alerts_dedup_and_state(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    config = TelegramConfig(bot_token="fake", chat_id="123", cooldown_hours=4.0)

    calls = []

    def fake_send(config, message):
        calls.append(message)
        return {"ok": True}

    monkeypatch.setattr("tasty.telegram_alerts.send_telegram_message", fake_send)

    rows = [
        {"symbol": "SPY", "strategy": "put-credit-spread", "expiration": "2025-01-17", "pnl": -250.0, "pnl_pct": -1.0},
        {"symbol": "QQQ", "strategy": "call-credit-spread", "expiration": "2025-01-17", "pnl": 125.0, "pnl_pct": 0.5},
    ]

    sent = send_trade_alerts(rows, config=config, state_path=state_path)
    assert len(sent) == 2
    assert len(calls) == 2

    # Second run should not re-alert within cooldown.
    sent = send_trade_alerts(rows, config=config, state_path=state_path)
    assert len(sent) == 0
    assert len(calls) == 2

    state = _load_state(state_path)
    assert "SPY::PUT-CREDIT-SPREAD::2025-01-17" in state
    assert "QQQ::CALL-CREDIT-SPREAD::2025-01-17" in state
    # 0.5 only crosses +10 tier.
    assert "PROFIT +10%" in state["QQQ::CALL-CREDIT-SPREAD::2025-01-17"]


def test_reset_alert_state(tmp_path, monkeypatch):
    state_path = tmp_path / "state.json"
    state_path.write_text(json.dumps({"key": {"MAX LOSS": "now"}}), encoding="utf-8")
    monkeypatch.setenv("TELEGRAM_ALERT_STATE_PATH", str(state_path))
    reset_alert_state()
    assert not state_path.exists()
