"""Telegram alerting for open-trade P/L thresholds.

Integrates with the existing `monitor` pipeline.  Alerts fire once per trade
when a position's P/L percentage crosses either:

  * -100% of max risk (pnl_pct <= -1.0)  -> "MAX LOSS"
  * +50% of max profit (pnl_pct >= 0.5) -> "PROFIT TARGET"

State is persisted to a small JSON file so the same alert is not re-sent on
subsequent runs unless the condition resets and then re-crosses.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv


ALERT_LOSS_THRESHOLD = -1.0
ALERT_PROFIT_THRESHOLD = 0.5
DEFAULT_COOLDOWN_HOURS = 4.0


class TelegramConfigError(Exception):
    """Raised when Telegram credentials are missing or invalid."""


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str
    chat_id: str
    cooldown_hours: float = DEFAULT_COOLDOWN_HOURS

    @classmethod
    def from_env(cls) -> "TelegramConfig":
        load_dotenv()
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
        cooldown = float(os.getenv("TELEGRAM_ALERT_COOLDOWN_HOURS", str(DEFAULT_COOLDOWN_HOURS)))
        if not token:
            raise TelegramConfigError("TELEGRAM_BOT_TOKEN is not set")
        if not chat_id:
            raise TelegramConfigError("TELEGRAM_CHAT_ID is not set")
        return cls(bot_token=token, chat_id=chat_id, cooldown_hours=cooldown)


def _state_path() -> Path:
    return Path(os.getenv("TELEGRAM_ALERT_STATE_PATH", ".telegram-alert-state.json")).resolve()


def _load_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def _save_state(path: Path, state: dict[str, Any]) -> None:
    path.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")


def _alert_key(row: dict[str, Any]) -> str:
    """Stable key for a trade so state survives quote/mark changes."""
    return "::".join(
        [
            str(row.get("symbol", "unknown")),
            str(row.get("strategy", "unknown")),
            str(row.get("expiration", "unknown")),
        ]
    ).upper()


def _is_already_alerted(state: dict[str, Any], key: str, alert_type: str, cooldown_hours: float) -> bool:
    last_sent = state.get(key, {}).get(alert_type)
    if not last_sent:
        return False
    try:
        last = datetime.fromisoformat(last_sent)
        age_hours = (datetime.now(timezone.utc) - last).total_seconds() / 3600
        return age_hours < cooldown_hours
    except ValueError:
        return False


def _format_message(row: dict[str, Any], alert_type: str) -> str:
    symbol = row.get("symbol", "unknown")
    strategy = row.get("strategy", "unknown")
    expiration = row.get("expiration", "unknown")
    dte = row.get("dte")
    strikes = row.get("strikes", "")
    quantity = row.get("quantity")
    entry_credit = row.get("entry_credit")
    current_mark = row.get("current_mark")
    pnl = row.get("pnl")
    pnl_pct = row.get("pnl_pct")
    max_risk = row.get("max_risk")
    underlying_price = row.get("underlying_price")
    threat = row.get("threat", "n/a")
    threat_detail = row.get("threat_detail", "")
    status = row.get("status", "unknown")
    action = row.get("action", "unknown")

    emoji = "🔴" if alert_type == "MAX LOSS" else "🟢"
    pct_text = f"{pnl_pct * 100:.0f}%" if isinstance(pnl_pct, (int, float)) else "n/a"
    pnl_text = f"${pnl:,.2f}" if isinstance(pnl, (int, float)) else "n/a"
    dte_text = f"{dte}DTE" if isinstance(dte, int) else "n/a"

    lines = [
        f"{emoji} <b>{alert_type}</b>  |  {dte_text}",
        "",
        f"<b>{symbol}</b> {strategy}",
    ]
    if strikes:
        lines.append(f"Strikes: {strikes}")
    if isinstance(quantity, int):
        lines.append(f"Qty: {quantity}x  |  Exp: {expiration}")
    else:
        lines.append(f"Exp: {expiration}")

    lines.append("")
    lines.append(f"💰 Entry: ${_money(entry_credit)}  →  Mark: ${_money(current_mark)}")
    lines.append(f"📈 P/L: {pnl_text} ({pct_text})")
    lines.append(f"🛡 Max Risk: ${_money(max_risk)}")

    if isinstance(underlying_price, (int, float)):
        lines.append(f"📊 Underlying: ${_money(underlying_price)}")
    if threat and threat != "n/a" and threat_detail:
        lines.append(f"⚠️ Threat: {threat} — {threat_detail}")

    lines.extend(["", f"🏷 Status: {status}", f"🎯 Action: {action}"])
    return "\n".join(lines)


def _money(value: Any) -> str:
    if isinstance(value, (int, float)):
        return f"${value:,.2f}"
    return "n/a"


def send_telegram_message(config: TelegramConfig, message: str) -> dict[str, Any]:
    """Send a plain-text (HTML) message via the Telegram Bot API."""
    url = f"https://api.telegram.org/bot{config.bot_token}/sendMessage"
    payload = {
        "chat_id": config.chat_id,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    with httpx.Client(timeout=30) as client:
        response = client.post(url, json=payload)
        response.raise_for_status()
        return response.json()


def evaluate_alerts(rows: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    """Return (row, alert_type) pairs that currently breach thresholds."""
    alerts: list[tuple[dict[str, Any], str]] = []
    for row in rows:
        pnl_pct = row.get("pnl_pct")
        if not isinstance(pnl_pct, (int, float)):
            continue
        if pnl_pct <= ALERT_LOSS_THRESHOLD:
            alerts.append((row, "MAX LOSS"))
        elif pnl_pct >= ALERT_PROFIT_THRESHOLD:
            alerts.append((row, "PROFIT TARGET"))
    return alerts


def send_trade_alerts(
    rows: list[dict[str, Any]],
    config: TelegramConfig | None = None,
    state_path: Path | None = None,
) -> list[tuple[dict[str, Any], str]]:
    """Send Telegram alerts for threshold-breaching rows, deduplicated by state.

    Returns the list of alerts that were actually sent.
    """
    if config is None:
        config = TelegramConfig.from_env()

    path = state_path or _state_path()
    state = _load_state(path)
    candidates = evaluate_alerts(rows)
    sent: list[tuple[dict[str, Any], str]] = []

    for row, alert_type in candidates:
        key = _alert_key(row)
        if _is_already_alerted(state, key, alert_type, config.cooldown_hours):
            continue

        message = _format_message(row, alert_type)
        send_telegram_message(config, message)

        state.setdefault(key, {})[alert_type] = datetime.now(timezone.utc).isoformat()
        sent.append((row, alert_type))

    if sent:
        _save_state(path, state)
    return sent


def reset_alert_state(state_path: Path | None = None) -> None:
    """Clear persisted alert state.  Useful for testing or after a deployment."""
    path = state_path or _state_path()
    if path.exists():
        path.unlink()
