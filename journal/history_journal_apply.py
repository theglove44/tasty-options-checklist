from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime

from .history_journal_repair_preview import CREATE_CANDIDATE, HistoryJournalSuggestion
from .models import JournalTrade


HISTORY_IMPORT_NOTE = (
    "Imported from tastytrade historical account history via guarded Stage 8 apply. "
    "Source: history-journal-apply suggestion {suggestion_id}."
)


@dataclass(frozen=True)
class HistoryJournalApplyPlan:
    suggestion: HistoryJournalSuggestion
    trade: JournalTrade | None
    refusal_reason: str | None = None


def normalize_suggestion_id(value: str | int | None) -> str | None:
    text = str(value or "").strip().upper()
    if not text:
        return None
    if text.isdigit():
        return f"SUG-{int(text):06d}"
    if text.startswith("SUG-") and text[4:].isdigit():
        return f"SUG-{int(text[4:]):06d}"
    return text


def find_suggestion(
    rows: list[HistoryJournalSuggestion],
    suggestion_id: str | int | None,
) -> HistoryJournalSuggestion | None:
    wanted = normalize_suggestion_id(suggestion_id)
    return next((row for row in rows if normalize_suggestion_id(row.suggestion_id) == wanted), None)


def _normalized_strategy(value: str | None) -> str:
    normalized = "-".join(str(value or "").strip().lower().replace("_", " ").replace("-", " ").split())
    aliases = {
        "single-long-call": "long-call",
        "single-short-call": "short-call",
        "single-long-put": "long-put",
        "single-short-put": "short-put",
    }
    return aliases.get(normalized, normalized)


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _canonical_legs(legs_json: str) -> list[dict[str, object]]:
    try:
        raw_legs = json.loads(legs_json or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(raw_legs, list):
        return []
    legs: list[dict[str, object]] = []
    for raw in raw_legs:
        if not isinstance(raw, dict):
            return []
        try:
            option_type = str(raw.get("option_type") or "").lower()
            strike = float(raw.get("strike"))
            quantity = float(raw.get("quantity"))
            expiration = str(raw.get("expiration") or "")
        except (TypeError, ValueError):
            return []
        if option_type not in {"call", "put"} or not expiration or quantity == 0:
            return []
        legs.append(
            {
                "symbol": str(raw.get("symbol") or ""),
                "streamer_symbol": raw.get("streamer_symbol"),
                "underlying": str(raw.get("underlying") or "").upper(),
                "expiration": expiration,
                "option_type": option_type,
                "strike": strike,
                "quantity": quantity,
                "average_open_price": None,
                "multiplier": int(raw.get("multiplier") or 100),
            }
        )
    return sorted(
        legs,
        key=lambda leg: (
            str(leg["option_type"]),
            float(leg["strike"]),
            float(leg["quantity"]),
        ),
    )


def _whole_quantity(legs: list[dict[str, object]]) -> int | None:
    quantities = {abs(float(leg["quantity"])) for leg in legs}
    if len(quantities) != 1:
        return None
    quantity = quantities.pop()
    if quantity <= 0 or not quantity.is_integer():
        return None
    return int(quantity)


def _cashflows_consistent(suggestion: HistoryJournalSuggestion) -> bool:
    if (
        suggestion.history_opening_cashflow is None
        or suggestion.history_closing_cashflow is None
        or suggestion.history_audit_cashflow is None
    ):
        return False
    expected = round(
        float(suggestion.history_opening_cashflow) + float(suggestion.history_closing_cashflow),
        2,
    )
    return abs(expected - round(float(suggestion.history_audit_cashflow), 2)) <= 0.01


def _strikes_text(legs: list[dict[str, object]]) -> str:
    groups: list[str] = []
    for option_type, suffix in (("put", "P"), ("call", "C")):
        matching = [leg for leg in legs if leg["option_type"] == option_type]
        matching.sort(key=lambda leg: (float(leg["quantity"]) >= 0, float(leg["strike"])))
        if matching:
            values = "/".join(f"{float(leg['strike']):g}" for leg in matching)
            groups.append(f"{values}{suffix}")
    return " ".join(groups)


def history_import_source_key(suggestion: HistoryJournalSuggestion) -> str:
    legs = _canonical_legs(suggestion.history_legs_json)
    payload = {
        "account": suggestion.account,
        "underlying": str(suggestion.underlying or "").upper(),
        "expiration": suggestion.expiration,
        "strategy": _normalized_strategy(suggestion.strategy),
        "open_time": suggestion.history_open_time,
        "close_time": suggestion.history_close_time,
        "open_order": suggestion.history_open_order,
        "close_order": suggestion.history_close_order,
        "legs": legs,
    }
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def history_import_trade_id(suggestion: HistoryJournalSuggestion) -> str:
    return f"history-{history_import_source_key(suggestion)[:24]}"


def _source_tag(suggestion: HistoryJournalSuggestion) -> str:
    return f"history-source:{history_import_source_key(suggestion)}"


def duplicate_history_import(
    suggestion: HistoryJournalSuggestion,
    trades: list[JournalTrade],
) -> JournalTrade | None:
    source_tag = _source_tag(suggestion)
    trade_id = history_import_trade_id(suggestion)
    wanted_legs = _canonical_legs(suggestion.history_legs_json)
    wanted_strategy = _normalized_strategy(suggestion.strategy)
    for trade in trades:
        if trade.trade_id == trade_id or source_tag in (trade.tags or ""):
            return trade
        if (
            trade.source_account == suggestion.account
            and trade.symbol.upper() == str(suggestion.underlying or "").upper()
            and trade.expiration == suggestion.expiration
            and _normalized_strategy(trade.strategy_type) == wanted_strategy
            and trade.opened_at == suggestion.history_open_time
            and _canonical_legs(trade.legs_json) == wanted_legs
            and (
                not suggestion.history_open_order
                or suggestion.history_open_order in f"{trade.notes} {trade.tags}"
            )
            and (
                not suggestion.history_close_order
                or suggestion.history_close_order in f"{trade.notes} {trade.tags}"
            )
        ):
            return trade
    return None


def _refusal_reason(suggestion: HistoryJournalSuggestion) -> str | None:
    if suggestion.action != CREATE_CANDIDATE:
        return f"suggestion action {suggestion.action} cannot be applied"
    if suggestion.confidence != "HIGH":
        return f"suggestion confidence {suggestion.confidence} cannot be applied"
    if suggestion.journal_trade_id:
        return "suggestion is already matched to an existing journal trade"
    required = {
        "account": suggestion.account,
        "underlying": suggestion.underlying,
        "expiration": suggestion.expiration,
        "strategy": suggestion.strategy,
        "open time": suggestion.history_open_time,
    }
    missing = [name for name, value in required.items() if not value]
    if missing:
        return f"missing required candidate fields: {', '.join(missing)}"
    if not suggestion.history_open_order:
        return "missing opening order ID"
    if not suggestion.history_close_time or not suggestion.history_close_order:
        return "high-confidence CREATE_CANDIDATE requires clean closing time and order ID"
    if not _cashflows_consistent(suggestion):
        return "historical opening, closing, and audit cashflows are incomplete or inconsistent"
    legs = _canonical_legs(suggestion.history_legs_json)
    if not legs:
        return "missing safe historical leg details"
    if any(
        str(leg["underlying"]).upper() != str(suggestion.underlying).upper()
        or str(leg["expiration"]) != suggestion.expiration
        for leg in legs
    ):
        return "historical leg details do not match the candidate underlying and expiration"
    if _whole_quantity(legs) is None:
        return "historical leg quantities are not a single safe whole-number strategy quantity"
    open_time = _parse_time(suggestion.history_open_time)
    close_time = _parse_time(suggestion.history_close_time)
    try:
        expiration = date.fromisoformat(str(suggestion.expiration))
    except ValueError:
        return "invalid candidate expiration"
    if open_time is None or close_time is None or close_time <= open_time:
        return "historical open and close times are invalid or out of order"
    if expiration < open_time.date():
        return "candidate expiration is before the historical open time"
    return None


def build_history_journal_apply_plan(
    suggestion: HistoryJournalSuggestion,
) -> HistoryJournalApplyPlan:
    refusal = _refusal_reason(suggestion)
    if refusal:
        return HistoryJournalApplyPlan(suggestion=suggestion, trade=None, refusal_reason=refusal)

    legs = _canonical_legs(suggestion.history_legs_json)
    quantity = _whole_quantity(legs)
    open_time = _parse_time(suggestion.history_open_time)
    expiration = date.fromisoformat(str(suggestion.expiration))
    assert quantity is not None
    assert open_time is not None
    opening_cashflow = round(float(suggestion.history_opening_cashflow), 2)
    closing_cashflow = round(float(suggestion.history_closing_cashflow), 2)
    per_contract = quantity * 100
    entry_credit = round(opening_cashflow / per_contract, 4) if opening_cashflow > 0 else None
    entry_debit = round(abs(opening_cashflow) / per_contract, 4) if opening_cashflow < 0 else None
    exit_credit = round(closing_cashflow / per_contract, 4) if closing_cashflow > 0 else None
    exit_debit = round(abs(closing_cashflow) / per_contract, 4) if closing_cashflow < 0 else None
    source_key = history_import_source_key(suggestion)
    note = (
        HISTORY_IMPORT_NOTE.format(suggestion_id=suggestion.suggestion_id)
        + f" Open order: {suggestion.history_open_order}."
        + f" Close order: {suggestion.history_close_order}."
        + f" history_audit_cashflow: {round(float(suggestion.history_audit_cashflow), 2):g} "
        "retained for audit only; official realised P/L was not imported."
    )
    tags = " ".join(
        [
            "[HISTORY-IMPORT]",
            "[STAGE8]",
            f"history-source:{source_key}",
            f"history-suggestion:{suggestion.suggestion_id}",
            f"open-order:{suggestion.history_open_order}",
            f"close-order:{suggestion.history_close_order}",
        ]
    )
    trade = JournalTrade(
        trade_id=history_import_trade_id(suggestion),
        opened_at=str(suggestion.history_open_time),
        closed_at=str(suggestion.history_close_time),
        symbol=str(suggestion.underlying).upper(),
        strategy_type=_normalized_strategy(suggestion.strategy),
        expiration=str(suggestion.expiration),
        dte_at_entry=(expiration - open_time.date()).days,
        quantity=quantity,
        strikes=_strikes_text(legs),
        entry_credit=entry_credit,
        entry_debit=entry_debit,
        exit_credit=exit_credit,
        exit_debit=exit_debit,
        net_opening_cashflow=opening_cashflow,
        net_closing_cashflow=closing_cashflow,
        max_risk=None,
        max_profit=None,
        realised_pnl=None,
        realised_pnl_source="UNKNOWN",
        pnl_pct_of_max=None,
        winner=None,
        status="CLOSED",
        opening_side="CREDIT" if opening_cashflow > 0 else "DEBIT" if opening_cashflow < 0 else "UNKNOWN",
        premium_capture=None,
        notes=note,
        tags=tags,
        source_account=suggestion.account,
        legs_json=json.dumps(legs, separators=(",", ":"), sort_keys=True),
    )
    return HistoryJournalApplyPlan(suggestion=suggestion, trade=trade)
