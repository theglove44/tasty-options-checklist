"""Telegram alerting for open-trade P/L thresholds and new-position events.

Integrates with the existing `monitor` pipeline.  Alerts fire once per trade
when a position's P/L percentage crosses one of the configured levels:

  * -100% of max risk (pnl_pct <= -1.0)  -> "MAX LOSS"
  * +10% of max profit                  -> "PROFIT +10%"
  * +25% of max profit                  -> "PROFIT +25%"
  * +40% of max profit                  -> "PROFIT +40%"

A separate "NEW POSITION" alert fires once per US equity options trading
session (ET day) when a position was opened that session and has not already
been announced.

State is persisted to a small JSON file so the same alert is not re-sent on
subsequent runs unless the condition resets and then re-crosses (or, for
new-position alerts, the next trading session begins).
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv


ALERT_LOSS_THRESHOLD = -1.0
PROFIT_TIERS = (0.10, 0.25, 0.40, 0.50)
NEW_POSITION_ALERT = "NEW POSITION"
DEFAULT_COOLDOWN_HOURS = 4.0
DEFAULT_SESSION_TZ = "America/New_York"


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


def _parse_datetime(value: Any) -> datetime | None:
    """Parse a created-at timestamp from a datetime object or ISO string."""
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt
        except ValueError:
            return None
    return None


def _today_in_session_tz() -> "date":
    return datetime.now(timezone.utc).astimezone(ZoneInfo(DEFAULT_SESSION_TZ)).date()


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
    """Time-based cooldown check for threshold alerts."""
    last_sent = state.get(key, {}).get(alert_type)
    if not last_sent:
        return False
    try:
        last = datetime.fromisoformat(last_sent)
        age_hours = (datetime.now(timezone.utc) - last).total_seconds() / 3600
        return age_hours < cooldown_hours
    except ValueError:
        return False


def _is_new_position_alerted(state: dict[str, Any], key: str) -> bool:
    """New-position alerts are once per ET trading session."""
    last_sent = state.get(key, {}).get(NEW_POSITION_ALERT)
    if not last_sent:
        return False
    last = _parse_datetime(last_sent)
    if last is None:
        return False
    return last.astimezone(ZoneInfo(DEFAULT_SESSION_TZ)).date() == _today_in_session_tz()


def _format_message(row: dict[str, Any], alert_type: str) -> str:
    symbol = row.get("symbol", "unknown")
    dte = row.get("dte")
    entry_credit = row.get("entry_credit")
    current_mark = row.get("current_mark")
    pnl = row.get("pnl")
    pnl_pct = row.get("pnl_pct")
    max_risk = row.get("max_risk")
    underlying_price = row.get("underlying_price")
    status = row.get("status", "unknown")
    action = row.get("action", "unknown")

    if alert_type == "MAX LOSS":
        emoji = "🔴"
    elif alert_type == NEW_POSITION_ALERT:
        emoji = "🔵"
    else:
        emoji = "🟢"

    pct_text = f"{pnl_pct * 100:.0f}%" if isinstance(pnl_pct, (int, float)) else "n/a"
    pnl_text = f"${pnl:,.2f}" if isinstance(pnl, (int, float)) else "n/a"
    dte_text = f"{dte}DTE" if isinstance(dte, int) else "n/a"

    lines = [
        f"{emoji} <b>{alert_type}</b>  |  {dte_text}",
        "",
        f"<b>{symbol}</b>",
        "",
        f"💰 Entry: {_money(entry_credit)}  →  Mark: {_money(current_mark)}",
        f"📈 P/L: {pnl_text} ({pct_text})",
        f"🛡 Max Risk: {_money(max_risk)}",
    ]

    if isinstance(underlying_price, (int, float)):
        lines.append(f"📊 Underlying: {_money(underlying_price)}")

    if alert_type == NEW_POSITION_ALERT:
        lines.extend(["", "🆕 New position opened today — added to watchlist."])
    else:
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
    """Return (row, alert_type) pairs that currently breach thresholds.

    A row can produce multiple candidates (e.g. a new position that is also
    already at a profit tier), but each alert_type is deduplicated by the
    caller against persisted state.
    """
    alerts: list[tuple[dict[str, Any], str]] = []
    for row in rows:
        # New-position event: once per ET trading session.
        created_at = _parse_datetime(row.get("created_at"))
        if created_at is not None:
            created_et_date = created_at.astimezone(ZoneInfo(DEFAULT_SESSION_TZ)).date()
            if created_et_date == _today_in_session_tz():
                alerts.append((row, NEW_POSITION_ALERT))

        pnl_pct = row.get("pnl_pct")
        if not isinstance(pnl_pct, (int, float)):
            continue
        if pnl_pct <= ALERT_LOSS_THRESHOLD:
            alerts.append((row, "MAX LOSS"))
            continue
        for tier in PROFIT_TIERS:
            if pnl_pct >= tier:
                alerts.append((row, f"PROFIT +{int(tier * 100)}%"))
    return alerts


def send_trade_alerts(
    rows: list[dict[str, Any]],
    config: TelegramConfig | None = None,
    state_path: Path | None = None,
) -> list[tuple[dict[str, Any], str]]:
    """Send Telegram alerts for threshold-breaching rows, deduplicated by state.

    Profit-tier alerts are collapsed: if a row crosses several profit levels
    at once, only the highest tier triggers a message, but every crossed tier
    is recorded in state so lower tiers are not re-fired until the cooldown
    resets.

    Returns the list of alerts that were actually sent.
    """
    if config is None:
        config = TelegramConfig.from_env()

    path = state_path or _state_path()
    state = _load_state(path)
    candidates = evaluate_alerts(rows)
    sent: list[tuple[dict[str, Any], str]] = []

    # Group candidates by alert key.  Profit tiers for the same row are
    # collapsed to a single message (the highest tier), but every crossed
    # tier is recorded in state to avoid spamming lower milestones.
    by_key: dict[str, list[tuple[dict[str, Any], str]]] = {}
    for row, alert_type in candidates:
        key = _alert_key(row)
        by_key.setdefault(key, []).append((row, alert_type))

    now = datetime.now(timezone.utc).isoformat()

    for key, candidate_list in by_key.items():
        profit_types = sorted(
            {alert_type for _, alert_type in candidate_list if alert_type.startswith("PROFIT +")},
            key=lambda t: int(t.split("+")[-1].replace("%", "")),
        )

        # Determine which alerts are actually fresh for this key.
        fresh: list[tuple[dict[str, Any], str]] = []
        for row, alert_type in candidate_list:
            if alert_type == NEW_POSITION_ALERT:
                if not _is_new_position_alerted(state, key):
                    fresh.append((row, alert_type))
                continue
            if not _is_already_alerted(state, key, alert_type, config.cooldown_hours):
                fresh.append((row, alert_type))

        if not fresh:
            continue

        # If profit tiers are fresh, send only the highest tier message and
        # record every crossed tier (sent or already-alerted) in state.
        if profit_types:
            highest = profit_types[-1]
            highest_row = next(row for row, alert_type in candidate_list if alert_type == highest)
            if any(alert_type == highest for _, alert_type in fresh):
                message = _format_message(highest_row, highest)
                send_telegram_message(config, message)
                sent.append((highest_row, highest))
            for tier in profit_types:
                state.setdefault(key, {})[tier] = now

        # Non-profit alerts (MAX LOSS / NEW POSITION) each get their own message.
        for row, alert_type in fresh:
            if alert_type.startswith("PROFIT +"):
                continue
            message = _format_message(row, alert_type)
            send_telegram_message(config, message)
            state.setdefault(key, {})[alert_type] = now
            sent.append((row, alert_type))

    if sent:
        _save_state(path, state)
    return sent


def reset_alert_state(state_path: Path | None = None) -> None:
    """Clear persisted alert state.  Useful for testing or after a deployment."""
    path = state_path or _state_path()
    if path.exists():
        path.unlink()
