from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from typing import Iterable

from .history_journal_audit import (
    CASHFLOW_MISMATCH,
    JOURNAL_ONLY,
    LOW_CONFIDENCE_IGNORED,
    MATCHED_TO_JOURNAL,
    MISSING_FROM_JOURNAL,
    POSSIBLE_ADJUSTMENT_REVIEW,
    STATUS_MISMATCH,
    STRATEGY_MISMATCH,
    HistoryJournalAuditRow,
)


CREATE_CANDIDATE = "CREATE_CANDIDATE"
REVIEW_EXISTING = "REVIEW_EXISTING"
REVIEW_ADJUSTMENT = "REVIEW_ADJUSTMENT"
IGNORE_LOW_CONFIDENCE = "IGNORE_LOW_CONFIDENCE"
NO_ACTION = "NO_ACTION"


SUGGESTION_ACTION_ORDER = (
    CREATE_CANDIDATE,
    REVIEW_EXISTING,
    REVIEW_ADJUSTMENT,
    IGNORE_LOW_CONFIDENCE,
    NO_ACTION,
)


@dataclass(frozen=True)
class HistoryJournalSuggestion:
    suggestion_id: str
    action: str
    confidence: str
    account: str | None
    underlying: str | None
    expiration: str | None
    strategy: str | None
    history_open_time: str | None
    history_close_time: str | None
    history_open_order: str | None
    history_close_order: str | None
    history_audit_cashflow: float | None
    journal_trade_id: str | None
    journal_status: str | None
    reason: str
    suggested_next_step: str
    audit_id: int
    history_opening_cashflow: float | None = None
    history_closing_cashflow: float | None = None
    history_legs_json: str = "[]"


@dataclass(frozen=True)
class HistoryJournalSuggestionSummary:
    suggestions_read: int
    create_candidate: int
    review_existing: int
    review_adjustment: int
    ignore_low_confidence: int
    no_action: int
    high_confidence: int
    medium_confidence: int
    low_confidence: int


@dataclass(frozen=True)
class HistoryJournalSuggestionPreview:
    rows: list[HistoryJournalSuggestion]
    summary: HistoryJournalSuggestionSummary


def _norm(value: str | None) -> str:
    return str(value or "").strip().upper()


def _unknown_strategy(value: str | None) -> bool:
    normalized = " ".join(str(value or "").strip().lower().replace("_", " ").replace("-", " ").split())
    return not normalized or normalized == "unknown complex"


def _normalized_strategy_key(value: str | None) -> str:
    normalized = "-".join(str(value or "").strip().lower().replace("_", " ").replace("-", " ").split())
    aliases = {
        "single-long-call": "long-call",
        "single-short-call": "short-call",
        "single-long-put": "long-put",
        "single-short-put": "short-put",
    }
    return aliases.get(normalized, normalized)


def _canonical_identity_legs(legs_json: str | None) -> list[dict[str, object]]:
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


def _identity_source_key(payload: dict[str, object]) -> str:
    canonical = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _history_identity_payload(
    *,
    account: str | None,
    underlying: str | None,
    expiration: str | None,
    strategy: str | None,
    history_open_time: str | None,
    history_close_time: str | None,
    history_open_order: str | None,
    history_close_order: str | None,
    history_legs_json: str | None,
) -> dict[str, object]:
    return {
        "account": account,
        "underlying": str(underlying or "").upper(),
        "expiration": expiration,
        "strategy": _normalized_strategy_key(strategy),
        "open_time": history_open_time,
        "close_time": history_close_time,
        "open_order": history_open_order,
        "close_order": history_close_order,
        "legs": _canonical_identity_legs(history_legs_json),
    }


def _journal_identity_payload(row: HistoryJournalAuditRow) -> dict[str, object]:
    return {
        "source": "journal",
        "account": row.account,
        "underlying": str(row.underlying or "").upper(),
        "expiration": row.expiration,
        "strategy": _normalized_strategy_key(row.journal_strategy or row.history_strategy),
        "journal_trade_id": row.journal_trade_id,
        "journal_open_time": row.journal_open_time,
        "journal_close_time": row.journal_close_time,
        "journal_status": row.journal_status,
        "journal_realised_pnl": row.journal_realised_pnl,
        "audit_status": row.audit_status,
        "reason": row.reason,
    }


def _has_history_identity(row: HistoryJournalAuditRow) -> bool:
    return bool(
        row.history_open_time
        or row.history_close_time
        or row.history_open_order
        or row.history_close_order
        or _canonical_identity_legs(row.history_legs_json)
    )


def history_audit_source_key(row: HistoryJournalAuditRow) -> str:
    if _has_history_identity(row):
        return _identity_source_key(
            _history_identity_payload(
                account=row.account,
                underlying=row.underlying,
                expiration=row.expiration,
                strategy=row.history_strategy or row.journal_strategy,
                history_open_time=row.history_open_time,
                history_close_time=row.history_close_time,
                history_open_order=row.history_open_order,
                history_close_order=row.history_close_order,
                history_legs_json=row.history_legs_json,
            )
        )
    return _identity_source_key(_journal_identity_payload(row))


def history_suggestion_source_key(suggestion: "HistoryJournalSuggestion") -> str:
    return _identity_source_key(
        _history_identity_payload(
            account=suggestion.account,
            underlying=suggestion.underlying,
            expiration=suggestion.expiration,
            strategy=suggestion.strategy,
            history_open_time=suggestion.history_open_time,
            history_close_time=suggestion.history_close_time,
            history_open_order=suggestion.history_open_order,
            history_close_order=suggestion.history_close_order,
            history_legs_json=suggestion.history_legs_json,
        )
    )


def stable_history_suggestion_id(row: HistoryJournalAuditRow) -> str:
    return f"SUG-{history_audit_source_key(row)[:12].upper()}"


def _complete_create_candidate(row: HistoryJournalAuditRow) -> bool:
    try:
        legs = json.loads(row.history_legs_json or "[]")
    except json.JSONDecodeError:
        legs = []
    cashflows_consistent = (
        row.history_opening_cashflow is not None
        and row.history_closing_cashflow is not None
        and row.history_audit_cashflow is not None
        and abs(
            round(float(row.history_opening_cashflow) + float(row.history_closing_cashflow), 2)
            - round(float(row.history_audit_cashflow), 2)
        )
        <= 0.01
    )
    return bool(
        row.account
        and row.underlying
        and row.expiration
        and not _unknown_strategy(row.history_strategy)
        and row.history_open_time
        and row.history_close_time
        and row.history_open_order
        and row.history_close_order
        and isinstance(legs, list)
        and legs
        and cashflows_consistent
    )


def _suggested_journal_status(row: HistoryJournalAuditRow) -> str | None:
    if row.journal_status:
        return row.journal_status
    if row.audit_status == MISSING_FROM_JOURNAL:
        return "CLOSED" if row.history_close_time else "OPEN"
    return None


def _suggestion_decision(row: HistoryJournalAuditRow) -> tuple[str, str, str, str]:
    if row.audit_status == POSSIBLE_ADJUSTMENT_REVIEW:
        return (
            REVIEW_ADJUSTMENT,
            "LOW",
            row.reason,
            "Review the historical orders and legs manually; do not create trade events or adjustment P/L automatically.",
        )
    if row.audit_status == LOW_CONFIDENCE_IGNORED or _unknown_strategy(row.history_strategy or row.journal_strategy):
        return (
            IGNORE_LOW_CONFIDENCE,
            "LOW",
            row.reason,
            "No action is recommended unless stronger lifecycle evidence becomes available.",
        )
    if row.audit_status == MISSING_FROM_JOURNAL:
        if _complete_create_candidate(row):
            return (
                CREATE_CANDIDATE,
                "HIGH",
                "complete high-confidence historical lifecycle is missing from the journal",
                "Review this candidate and retain its suggestion_id for a future guarded manual apply command.",
            )
        return (
            IGNORE_LOW_CONFIDENCE,
            "LOW",
            f"{row.reason}; evidence is incomplete for a safe journal candidate",
            "No action is recommended until opening, closing, order, strategy, and cashflow evidence is complete.",
        )
    if row.audit_status in {CASHFLOW_MISMATCH, STATUS_MISMATCH, STRATEGY_MISMATCH, JOURNAL_ONLY}:
        return (
            REVIEW_EXISTING,
            "MEDIUM" if row.confidence != "LOW" else "LOW",
            row.reason,
            "Review the existing journal row against this Stage 6 finding; do not edit it automatically.",
        )
    if row.audit_status == MATCHED_TO_JOURNAL:
        return (
            NO_ACTION,
            row.confidence if row.confidence in {"HIGH", "MEDIUM", "LOW"} else "MEDIUM",
            row.reason,
            "No action is recommended because history and the journal agree.",
        )
    return (
        IGNORE_LOW_CONFIDENCE,
        "LOW",
        f"unsupported Stage 6 audit status: {row.audit_status}",
        "No action is recommended.",
    )


def _suggestion_from_audit(row: HistoryJournalAuditRow) -> HistoryJournalSuggestion:
    action, confidence, reason, next_step = _suggestion_decision(row)
    return HistoryJournalSuggestion(
        suggestion_id=stable_history_suggestion_id(row),
        action=action,
        confidence=confidence,
        account=row.account,
        underlying=row.underlying,
        expiration=row.expiration,
        strategy=row.history_strategy or row.journal_strategy,
        history_open_time=row.history_open_time,
        history_close_time=row.history_close_time,
        history_open_order=row.history_open_order,
        history_close_order=row.history_close_order,
        history_audit_cashflow=row.history_audit_cashflow,
        journal_trade_id=row.journal_trade_id,
        journal_status=_suggested_journal_status(row),
        reason=reason,
        suggested_next_step=next_step,
        audit_id=row.audit_id,
        history_opening_cashflow=row.history_opening_cashflow,
        history_closing_cashflow=row.history_closing_cashflow,
        history_legs_json=row.history_legs_json,
    )


def _summary(rows: list[HistoryJournalSuggestion]) -> HistoryJournalSuggestionSummary:
    actions = Counter(row.action for row in rows)
    confidence = Counter(row.confidence for row in rows)
    return HistoryJournalSuggestionSummary(
        suggestions_read=len(rows),
        create_candidate=actions[CREATE_CANDIDATE],
        review_existing=actions[REVIEW_EXISTING],
        review_adjustment=actions[REVIEW_ADJUSTMENT],
        ignore_low_confidence=actions[IGNORE_LOW_CONFIDENCE],
        no_action=actions[NO_ACTION],
        high_confidence=confidence["HIGH"],
        medium_confidence=confidence["MEDIUM"],
        low_confidence=confidence["LOW"],
    )


def build_history_journal_suggestion_preview(
    audit_rows: Iterable[HistoryJournalAuditRow],
) -> HistoryJournalSuggestionPreview:
    rows = [_suggestion_from_audit(row) for row in audit_rows]
    return HistoryJournalSuggestionPreview(rows=rows, summary=_summary(rows))


def normalize_suggestion_action(action: str | None) -> str | None:
    normalized = _norm(action)
    return normalized or None
