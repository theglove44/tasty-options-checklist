from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Iterable

from .history_lifecycle_matches_preview import (
    AMBIGUOUS,
    CLOSE_UNMATCHED,
    IGNORED_LOW_CONFIDENCE,
    MATCHED,
    OPEN_UNMATCHED,
    POSSIBLE_ADJUSTMENT,
    HistoryLifecycleMatchPreview,
)
from .models import JournalTrade


MATCHED_TO_JOURNAL = "MATCHED_TO_JOURNAL"
MISSING_FROM_JOURNAL = "MISSING_FROM_JOURNAL"
JOURNAL_ONLY = "JOURNAL_ONLY"
CASHFLOW_MISMATCH = "CASHFLOW_MISMATCH"
STATUS_MISMATCH = "STATUS_MISMATCH"
STRATEGY_MISMATCH = "STRATEGY_MISMATCH"
POSSIBLE_ADJUSTMENT_REVIEW = "POSSIBLE_ADJUSTMENT_REVIEW"
LOW_CONFIDENCE_IGNORED = "LOW_CONFIDENCE_IGNORED"


AUDIT_STATUS_ORDER = (
    MATCHED_TO_JOURNAL,
    MISSING_FROM_JOURNAL,
    JOURNAL_ONLY,
    CASHFLOW_MISMATCH,
    STATUS_MISMATCH,
    STRATEGY_MISMATCH,
    POSSIBLE_ADJUSTMENT_REVIEW,
    LOW_CONFIDENCE_IGNORED,
)


@dataclass(frozen=True)
class HistoryJournalLegKey:
    option_type: str
    strike: float
    side: str
    quantity: float


@dataclass(frozen=True)
class HistoryJournalAuditRow:
    audit_id: int
    account: str | None
    underlying: str | None
    expiration: str | None
    history_strategy: str | None
    journal_strategy: str | None
    audit_status: str
    history_open_time: str | None
    journal_open_time: str | None
    history_close_time: str | None
    journal_close_time: str | None
    history_open_order: str | None
    history_close_order: str | None
    history_audit_cashflow: float | None
    journal_realised_pnl: float | None
    confidence: str
    reason: str
    journal_status: str | None = None
    history_match_id: int | None = None
    journal_trade_id: str | None = None
    history_opening_cashflow: float | None = None
    history_closing_cashflow: float | None = None
    history_legs_json: str = "[]"


@dataclass(frozen=True)
class HistoryJournalAuditSummary:
    historical_match_rows_read: int
    journal_trades_read: int
    matched_to_journal: int
    missing_from_journal: int
    journal_only: int
    cashflow_mismatch: int
    strategy_mismatch: int
    status_mismatch: int
    possible_adjustment_review: int
    low_confidence_ignored: int


@dataclass(frozen=True)
class HistoryJournalAudit:
    rows: list[HistoryJournalAuditRow]
    summary: HistoryJournalAuditSummary


def _norm(value: str | None) -> str:
    return str(value or "").strip().upper()


def _norm_strategy(value: str | None) -> str:
    return " ".join(str(value or "").strip().lower().replace("_", " ").replace("-", " ").split())


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _same_calendar_day(left: str | None, right: str | None) -> bool:
    left_time = _parse_time(left)
    right_time = _parse_time(right)
    if left_time is None or right_time is None:
        return True
    return left_time.date() == right_time.date()


def _cashflow_mismatch(history_value: float | None, journal_value: float | None) -> bool:
    if history_value is None or journal_value is None:
        return False
    return abs(round(float(history_value), 2) - round(float(journal_value), 2)) > 0.01


def _invert_side(side: str) -> str:
    side = _norm(side)
    if side == "BUY":
        return "SELL"
    if side == "SELL":
        return "BUY"
    return side


def _parse_quantity(parts: list[str]) -> float:
    for part in parts:
        if part.startswith("x"):
            try:
                return abs(float(part[1:]))
            except ValueError:
                return 1.0
    return 1.0


def _history_leg_from_summary(summary: str) -> HistoryJournalLegKey | None:
    text = summary.split(":", 1)[-1].strip()
    parts = text.split()
    if len(parts) < 4:
        return None
    side = _norm(parts[0])
    open_close = _norm(parts[1])
    try:
        strike = float(parts[2])
    except ValueError:
        return None
    option_type = str(parts[3]).lower()
    if option_type not in {"call", "put"}:
        return None
    open_equivalent_side = _invert_side(side) if open_close == "CLOSE" else side
    return HistoryJournalLegKey(
        option_type=option_type,
        strike=strike,
        side=open_equivalent_side,
        quantity=_parse_quantity(parts[4:]),
    )


def history_leg_keys(row: HistoryLifecycleMatchPreview) -> tuple[HistoryJournalLegKey, ...]:
    summaries = list(row.leg_summaries)
    open_summaries = [summary for summary in summaries if summary.startswith("OPEN:")]
    if open_summaries:
        summaries = open_summaries
    elif any(" OPEN " in f" {summary} " for summary in summaries):
        summaries = [summary for summary in summaries if " OPEN " in f" {summary} "]
    keys = [key for summary in summaries if (key := _history_leg_from_summary(summary)) is not None]
    return tuple(sorted(keys, key=lambda item: (item.option_type, item.strike, item.side, item.quantity)))


def journal_leg_keys(trade: JournalTrade) -> tuple[HistoryJournalLegKey, ...]:
    try:
        raw_legs = json.loads(trade.legs_json or "[]")
    except json.JSONDecodeError:
        return ()
    keys: list[HistoryJournalLegKey] = []
    for raw in raw_legs if isinstance(raw_legs, list) else []:
        try:
            quantity = float(raw.get("quantity"))
            keys.append(
                HistoryJournalLegKey(
                    option_type=str(raw.get("option_type") or "").lower(),
                    strike=float(raw.get("strike")),
                    side="BUY" if quantity > 0 else "SELL",
                    quantity=abs(quantity),
                )
            )
        except (TypeError, ValueError):
            continue
    return tuple(sorted(keys, key=lambda item: (item.option_type, item.strike, item.side, item.quantity)))


def history_legs_json(row: HistoryLifecycleMatchPreview) -> str:
    legs = [
        {
            "symbol": "",
            "streamer_symbol": None,
            "underlying": row.underlying,
            "expiration": row.expiration,
            "option_type": leg.option_type,
            "strike": leg.strike,
            "quantity": leg.quantity if leg.side == "BUY" else -leg.quantity,
            "average_open_price": None,
            "multiplier": 100,
        }
        for leg in history_leg_keys(row)
    ]
    return json.dumps(legs, separators=(",", ":"), sort_keys=True)


def _order_id_in_trade(row: HistoryLifecycleMatchPreview, trade: JournalTrade) -> bool:
    haystack = " ".join(
        [
            trade.trade_id or "",
            trade.notes or "",
            trade.tags or "",
        ]
    )
    return any(order_id and str(order_id) in haystack for order_id in (row.open_order_id, row.close_order_id))


def _account_compatible(row: HistoryLifecycleMatchPreview, trade: JournalTrade) -> bool:
    return not (row.account and trade.source_account and row.account != trade.source_account)


def _history_expected_status(row: HistoryLifecycleMatchPreview) -> str:
    return "CLOSED" if row.close_time else "OPEN"


def _journal_status_group(trade: JournalTrade) -> str:
    status = _norm(trade.status)
    if status in {"CLOSED", "EXPIRED"}:
        return "CLOSED"
    if status in {"OPEN", "ADJUSTED", "REVIEW"}:
        return "OPEN"
    return status or "UNKNOWN"


def _candidate_score(row: HistoryLifecycleMatchPreview, trade: JournalTrade) -> int | None:
    if not _account_compatible(row, trade):
        return None
    if _norm(row.underlying) != _norm(trade.symbol):
        return None
    if str(row.expiration or "") != str(trade.expiration or ""):
        return None
    if not _same_calendar_day(row.open_time, trade.opened_at):
        return None
    if row.close_time and trade.closed_at and not _same_calendar_day(row.close_time, trade.closed_at):
        return None

    history_legs = history_leg_keys(row)
    journal_legs = journal_leg_keys(trade)
    if history_legs and journal_legs and history_legs != journal_legs:
        return None

    order_match = _order_id_in_trade(row, trade)
    strategy_match = _norm_strategy(row.strategy) == _norm_strategy(trade.strategy_type)
    open_date_match = row.open_time is not None and trade.opened_at is not None and _same_calendar_day(row.open_time, trade.opened_at)
    strong_match = order_match or (history_legs and journal_legs and history_legs == journal_legs) or (open_date_match and strategy_match)
    if not strong_match:
        return None

    score = 0
    if row.account and trade.source_account and row.account == trade.source_account:
        score += 2
    score += 6
    if history_legs and journal_legs and history_legs == journal_legs:
        score += 5
    if row.open_time and trade.opened_at:
        score += 2
    if row.close_time and trade.closed_at:
        score += 2
    if order_match:
        score += 4
    if strategy_match:
        score += 1
    return score


def _best_journal_candidate(
    row: HistoryLifecycleMatchPreview,
    trades: list[JournalTrade],
    consumed_trade_ids: set[str],
) -> tuple[JournalTrade | None, bool]:
    candidates: list[tuple[int, JournalTrade]] = []
    for trade in trades:
        if trade.trade_id in consumed_trade_ids:
            continue
        score = _candidate_score(row, trade)
        if score is not None:
            candidates.append((score, trade))
    if not candidates:
        return None, False
    candidates.sort(key=lambda item: (-item[0], item[1].trade_id))
    if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
        return None, True
    return candidates[0][1], False


def _audit_status_for_match(row: HistoryLifecycleMatchPreview, trade: JournalTrade) -> str:
    if _norm_strategy(row.strategy) != _norm_strategy(trade.strategy_type):
        return STRATEGY_MISMATCH
    if _history_expected_status(row) != _journal_status_group(trade):
        return STATUS_MISMATCH
    if _cashflow_mismatch(row.audit_net_cashflow, trade.realised_pnl):
        return CASHFLOW_MISMATCH
    return MATCHED_TO_JOURNAL


def _match_reason(row: HistoryLifecycleMatchPreview, trade: JournalTrade, audit_status: str) -> str:
    if audit_status == STRATEGY_MISMATCH:
        return f"history strategy {row.strategy} differs from journal strategy {trade.strategy_type}"
    if audit_status == STATUS_MISMATCH:
        return f"history expected {_history_expected_status(row)} but journal status is {trade.status}"
    if audit_status == CASHFLOW_MISMATCH:
        return (
            f"history_audit_cashflow {row.audit_net_cashflow} differs from "
            f"journal_realised_pnl {trade.realised_pnl}; journal was not changed"
        )
    return "conservative history lifecycle row matched existing journal trade"


def _confidence_for_match(row: HistoryLifecycleMatchPreview, trade: JournalTrade, audit_status: str) -> str:
    if audit_status == MATCHED_TO_JOURNAL and row.confidence == "HIGH" and journal_leg_keys(trade):
        return "HIGH"
    if audit_status in {STRATEGY_MISMATCH, STATUS_MISMATCH, CASHFLOW_MISMATCH}:
        return "MEDIUM"
    return "MEDIUM" if row.confidence != "LOW" else "LOW"


def _row_from_history(
    row: HistoryLifecycleMatchPreview,
    audit_status: str,
    reason: str,
    confidence: str,
    trade: JournalTrade | None = None,
) -> HistoryJournalAuditRow:
    return HistoryJournalAuditRow(
        audit_id=0,
        account=row.account or (trade.source_account if trade else None),
        underlying=row.underlying or (trade.symbol if trade else None),
        expiration=row.expiration or (trade.expiration if trade else None),
        history_strategy=row.strategy,
        journal_strategy=trade.strategy_type if trade else None,
        audit_status=audit_status,
        history_open_time=row.open_time,
        journal_open_time=trade.opened_at if trade else None,
        history_close_time=row.close_time,
        journal_close_time=trade.closed_at if trade else None,
        history_open_order=row.open_order_id,
        history_close_order=row.close_order_id,
        history_audit_cashflow=row.audit_net_cashflow,
        journal_realised_pnl=trade.realised_pnl if trade else None,
        journal_status=trade.status if trade else None,
        confidence=confidence,
        reason=reason,
        history_match_id=row.match_id,
        journal_trade_id=trade.trade_id if trade else None,
        history_opening_cashflow=row.open_cashflow,
        history_closing_cashflow=row.close_cashflow,
        history_legs_json=history_legs_json(row),
    )


def _row_from_journal(trade: JournalTrade) -> HistoryJournalAuditRow:
    return HistoryJournalAuditRow(
        audit_id=0,
        account=trade.source_account,
        underlying=trade.symbol,
        expiration=trade.expiration,
        history_strategy=None,
        journal_strategy=trade.strategy_type,
        audit_status=JOURNAL_ONLY,
        history_open_time=None,
        journal_open_time=trade.opened_at,
        history_close_time=None,
        journal_close_time=trade.closed_at,
        history_open_order=None,
        history_close_order=None,
        history_audit_cashflow=None,
        journal_realised_pnl=trade.realised_pnl,
        journal_status=trade.status,
        confidence="MEDIUM",
        reason="journal trade has no conservative historical lifecycle match",
        history_match_id=None,
        journal_trade_id=trade.trade_id,
    )


def _audit_sort_key(row: HistoryJournalAuditRow) -> tuple[str, str, str, str, str]:
    first_time = row.history_open_time or row.journal_open_time or row.history_close_time or row.journal_close_time or ""
    return (first_time, row.account or "", row.underlying or "", row.expiration or "", row.audit_status)


def _with_audit_ids(rows: Iterable[HistoryJournalAuditRow]) -> list[HistoryJournalAuditRow]:
    sorted_rows = sorted(rows, key=_audit_sort_key)
    return [replace(row, audit_id=index) for index, row in enumerate(sorted_rows, start=1)]


def _summary(rows: list[HistoryJournalAuditRow], historical_count: int, journal_count: int) -> HistoryJournalAuditSummary:
    counts = Counter(row.audit_status for row in rows)
    return HistoryJournalAuditSummary(
        historical_match_rows_read=historical_count,
        journal_trades_read=journal_count,
        matched_to_journal=counts[MATCHED_TO_JOURNAL],
        missing_from_journal=counts[MISSING_FROM_JOURNAL],
        journal_only=counts[JOURNAL_ONLY],
        cashflow_mismatch=counts[CASHFLOW_MISMATCH],
        strategy_mismatch=counts[STRATEGY_MISMATCH],
        status_mismatch=counts[STATUS_MISMATCH],
        possible_adjustment_review=counts[POSSIBLE_ADJUSTMENT_REVIEW],
        low_confidence_ignored=counts[LOW_CONFIDENCE_IGNORED],
    )


def build_history_journal_audit(
    history_rows: Iterable[HistoryLifecycleMatchPreview],
    journal_trades: Iterable[JournalTrade],
) -> HistoryJournalAudit:
    history = list(history_rows)
    trades = list(journal_trades)
    rows: list[HistoryJournalAuditRow] = []
    consumed_trade_ids: set[str] = set()

    for history_row in history:
        if history_row.status == POSSIBLE_ADJUSTMENT:
            rows.append(
                _row_from_history(
                    history_row,
                    POSSIBLE_ADJUSTMENT_REVIEW,
                    "Stage 5 classified this as a possible adjustment/roll; review manually",
                    "LOW",
                )
            )
            continue
        if history_row.confidence == "LOW" or history_row.status in {AMBIGUOUS, IGNORED_LOW_CONFIDENCE}:
            rows.append(
                _row_from_history(
                    history_row,
                    LOW_CONFIDENCE_IGNORED,
                    f"low-confidence history row was not matched to journal: {history_row.reason}",
                    "LOW",
                )
            )
            continue
        if history_row.status not in {MATCHED, OPEN_UNMATCHED, CLOSE_UNMATCHED}:
            rows.append(
                _row_from_history(
                    history_row,
                    LOW_CONFIDENCE_IGNORED,
                    f"unsupported Stage 5 status for journal audit: {history_row.status}",
                    "LOW",
                )
            )
            continue

        candidate, ambiguous = _best_journal_candidate(history_row, trades, consumed_trade_ids)
        if ambiguous:
            rows.append(
                _row_from_history(
                    history_row,
                    LOW_CONFIDENCE_IGNORED,
                    "multiple journal trades matched this history row with equal confidence; no forced match",
                    "LOW",
                )
            )
            continue
        if candidate is None:
            rows.append(
                _row_from_history(
                    history_row,
                    MISSING_FROM_JOURNAL,
                    "no conservative journal trade matched this historical lifecycle row",
                    "MEDIUM" if history_row.confidence != "LOW" else "LOW",
                )
            )
            continue

        audit_status = _audit_status_for_match(history_row, candidate)
        rows.append(
            _row_from_history(
                history_row,
                audit_status,
                _match_reason(history_row, candidate, audit_status),
                _confidence_for_match(history_row, candidate, audit_status),
                candidate,
            )
        )
        consumed_trade_ids.add(candidate.trade_id)

    rows.extend(_row_from_journal(trade) for trade in trades if trade.trade_id not in consumed_trade_ids)
    rows = _with_audit_ids(rows)
    return HistoryJournalAudit(rows=rows, summary=_summary(rows, len(history), len(trades)))


def normalize_history_journal_audit_status(status: str | None) -> str | None:
    normalized = _norm(status)
    return normalized or None
