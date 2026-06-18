from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Iterable

from .history_lifecycle_preview import HistoryLifecycleLeg, HistoryLifecyclePreview


MATCHED = "MATCHED"
OPEN_UNMATCHED = "OPEN_UNMATCHED"
CLOSE_UNMATCHED = "CLOSE_UNMATCHED"
POSSIBLE_ADJUSTMENT = "POSSIBLE_ADJUSTMENT"
AMBIGUOUS = "AMBIGUOUS"
IGNORED_LOW_CONFIDENCE = "IGNORED_LOW_CONFIDENCE"


@dataclass(frozen=True)
class MatchLegSignature:
    option_type: str
    strike: float
    side: str
    quantity: float


@dataclass(frozen=True)
class HistoryLifecycleMatchPreview:
    match_id: int
    account: str
    underlying: str | None
    expiration: str | None
    strategy: str
    status: str
    open_time: str | None
    close_time: str | None
    open_order_id: str | None
    close_order_id: str | None
    open_cashflow: float | None
    close_cashflow: float | None
    audit_net_cashflow: float | None
    confidence: str
    reason: str
    leg_summaries: tuple[str, ...] = ()
    preview_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class HistoryLifecycleMatchSummary:
    preview_groups_read: int
    clean_open_groups: int
    clean_close_groups: int
    matched_lifecycles: int
    unmatched_opens: int
    unmatched_closes: int
    possible_adjustments: int
    ambiguous_groups: int
    ignored_low_confidence: int
    low_confidence_reasons: tuple[str, ...]


@dataclass(frozen=True)
class HistoryLifecycleMatchAudit:
    rows: list[HistoryLifecycleMatchPreview]
    summary: HistoryLifecycleMatchSummary


def _norm(value: str | None) -> str:
    return str(value or "").strip().upper()


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _close_after_open(open_preview: HistoryLifecyclePreview, close_preview: HistoryLifecyclePreview) -> bool:
    open_time = _parse_time(open_preview.executed_at)
    close_time = _parse_time(close_preview.executed_at)
    if open_time is None or close_time is None:
        return False
    return close_time > open_time


def _invert_side(side: str) -> str:
    side = _norm(side)
    if side == "BUY":
        return "SELL"
    if side == "SELL":
        return "BUY"
    return side


def _open_equivalent_side(preview: HistoryLifecyclePreview, leg: HistoryLifecycleLeg) -> str:
    if preview.opened_or_closed == "CLOSE":
        return _invert_side(leg.side)
    return _norm(leg.side)


def open_equivalent_leg_signatures(preview: HistoryLifecyclePreview) -> tuple[MatchLegSignature, ...] | None:
    if preview.opened_or_closed not in {"OPEN", "CLOSE"}:
        return None
    signatures: list[MatchLegSignature] = []
    for leg in preview.leg_details:
        if not leg.option_type or leg.strike is None or not leg.side or leg.quantity is None:
            return None
        signatures.append(
            MatchLegSignature(
                option_type=str(leg.option_type).lower(),
                strike=float(leg.strike),
                side=_open_equivalent_side(preview, leg),
                quantity=abs(float(leg.quantity)),
            )
        )
    return tuple(sorted(signatures, key=lambda item: (item.option_type, item.strike, item.side, item.quantity)))


def _two_leg_strategy(legs: tuple[MatchLegSignature, ...]) -> str | None:
    if len(legs) != 2:
        return None
    left, right = sorted(legs, key=lambda item: item.strike)
    if left.strike == right.strike or left.option_type != right.option_type:
        return None
    if left.quantity != right.quantity:
        return None
    if left.option_type == "put":
        if right.side == "SELL" and left.side == "BUY":
            return "put credit spread"
        if right.side == "BUY" and left.side == "SELL":
            return "put debit spread"
    if left.option_type == "call":
        if left.side == "SELL" and right.side == "BUY":
            return "call credit spread"
        if left.side == "BUY" and right.side == "SELL":
            return "call debit spread"
    return None


def _iron_fly(legs: tuple[MatchLegSignature, ...]) -> bool:
    puts = [leg for leg in legs if leg.option_type == "put"]
    calls = [leg for leg in legs if leg.option_type == "call"]
    if len(puts) != 2 or len(calls) != 2:
        return False
    short_puts = [leg for leg in puts if leg.side == "SELL"]
    short_calls = [leg for leg in calls if leg.side == "SELL"]
    long_puts = [leg for leg in puts if leg.side == "BUY"]
    long_calls = [leg for leg in calls if leg.side == "BUY"]
    if len(short_puts) != 1 or len(short_calls) != 1 or len(long_puts) != 1 or len(long_calls) != 1:
        return False
    return (
        short_puts[0].strike == short_calls[0].strike
        and long_puts[0].strike < short_puts[0].strike < long_calls[0].strike
    )


def canonical_strategy_for_signatures(signatures: tuple[MatchLegSignature, ...] | None) -> str:
    if not signatures:
        return "unknown complex"
    if len(signatures) == 1:
        leg = signatures[0]
        side = "long" if leg.side == "BUY" else "short" if leg.side == "SELL" else "unknown"
        if side != "unknown" and leg.option_type in {"call", "put"}:
            return f"single {side} {leg.option_type}"
        return "unknown complex"
    if len(signatures) == 2:
        strategy = _two_leg_strategy(signatures)
        return strategy or "unknown complex"
    if len(signatures) == 4:
        if _iron_fly(signatures):
            return "iron fly"
        puts = tuple(leg for leg in signatures if leg.option_type == "put")
        calls = tuple(leg for leg in signatures if leg.option_type == "call")
        if len(puts) == 2 and len(calls) == 2:
            put_strategy = _two_leg_strategy(puts)
            call_strategy = _two_leg_strategy(calls)
            if put_strategy == "put credit spread" and call_strategy == "call credit spread":
                return "iron condor"
    return "unknown complex"


def preview_match_strategy(preview: HistoryLifecyclePreview) -> str:
    return canonical_strategy_for_signatures(open_equivalent_leg_signatures(preview))


def _preview_leg_summary(preview: HistoryLifecyclePreview) -> str:
    if preview.leg_summaries:
        return " / ".join(preview.leg_summaries)
    return preview.legs or "UNKNOWN"


def _preview_context(preview: HistoryLifecyclePreview, strategy: str) -> str:
    return (
        f"order {preview.order_id or 'UNKNOWN'}, time {preview.executed_at or 'UNKNOWN'}, "
        f"{preview.underlying_symbol or 'UNKNOWN'} {preview.expiration or 'UNKNOWN'}, "
        f"{strategy}, strikes {preview.legs or _preview_leg_summary(preview)}"
    )


def _prefixed_leg_summaries(label: str, preview: HistoryLifecyclePreview) -> tuple[str, ...]:
    return tuple(f"{label}: {summary}" for summary in preview.leg_summaries)


def _unsupported_signature_reason(
    preview: HistoryLifecyclePreview,
    signatures: tuple[MatchLegSignature, ...],
) -> str:
    detail = _preview_leg_summary(preview)
    if len(signatures) == 1:
        leg = signatures[0]
        return f"single-leg group has unsupported side or option type: {leg.side} {leg.option_type}; legs {detail}"
    if len(signatures) == 2:
        left, right = sorted(signatures, key=lambda item: item.strike)
        if left.option_type != right.option_type:
            return f"two-leg group mixes option types and cannot be treated as a vertical: {detail}"
        if left.strike == right.strike:
            return f"two-leg group has duplicate strikes and cannot be treated as a vertical: {detail}"
        if {left.side, right.side} != {"BUY", "SELL"}:
            return f"two-leg group does not have one BUY and one SELL side: {detail}"
        if left.quantity != right.quantity:
            return f"leg quantity mismatch prevents clean vertical matching: {detail}"
        return f"unsupported two-leg structure after side normalization: {detail}"
    if len(signatures) == 3:
        return f"unsupported three-leg structure; clean matching supports singles, verticals, iron condors, and iron flies only: {detail}"
    if len(signatures) == 4:
        return f"unsupported four-leg structure; not a recognized iron condor or iron fly: {detail}"
    return f"unsupported {len(signatures)}-leg structure for clean lifecycle matching: {detail}"


def matchability_issue(preview: HistoryLifecyclePreview) -> str | None:
    if preview.opened_or_closed not in {"OPEN", "CLOSE"}:
        return f"{preview.opened_or_closed} groups are not clean OPEN/CLOSE lifecycle candidates"
    missing_group_fields = []
    if not preview.source_account:
        missing_group_fields.append("source_account")
    if not preview.executed_at:
        missing_group_fields.append("executed_at")
    if not preview.underlying_symbol:
        missing_group_fields.append("underlying")
    if not preview.expiration:
        missing_group_fields.append("expiration")
    if missing_group_fields:
        return f"missing required group fields for matching: {', '.join(missing_group_fields)}"
    missing_leg_fields = []
    for index, leg in enumerate(preview.leg_details, start=1):
        fields = []
        if not leg.option_type:
            fields.append("option_type")
        if leg.strike is None:
            fields.append("strike")
        if not leg.side:
            fields.append("side")
        if leg.quantity is None:
            fields.append("quantity")
        if fields:
            missing_leg_fields.append(f"leg {index} missing {', '.join(fields)}")
    if missing_leg_fields:
        return "; ".join(missing_leg_fields)
    signatures = open_equivalent_leg_signatures(preview)
    strategy = canonical_strategy_for_signatures(signatures)
    if signatures and strategy != "unknown complex":
        return None
    if not signatures:
        return f"missing usable leg signatures: {_preview_leg_summary(preview)}"
    return _unsupported_signature_reason(preview, signatures)


def _match_key(preview: HistoryLifecyclePreview) -> tuple[str, str, str, str, tuple[MatchLegSignature, ...]] | None:
    signatures = open_equivalent_leg_signatures(preview)
    strategy = canonical_strategy_for_signatures(signatures)
    if not signatures or strategy == "unknown complex":
        return None
    if not preview.source_account or not preview.executed_at or not preview.underlying_symbol or not preview.expiration:
        return None
    return (
        preview.source_account,
        str(preview.underlying_symbol or "").upper(),
        str(preview.expiration or ""),
        strategy,
        signatures,
    )


def _clean_matchable(preview: HistoryLifecyclePreview) -> bool:
    return _match_key(preview) is not None and preview.opened_or_closed in {"OPEN", "CLOSE"}


def _cashflow_sum(left: float | None, right: float | None) -> float | None:
    if left is None or right is None:
        return None
    return round(float(left) + float(right), 2)


def _confidence_for_match(open_preview: HistoryLifecyclePreview, close_preview: HistoryLifecyclePreview) -> str:
    if (
        open_preview.order_id
        and close_preview.order_id
        and open_preview.net_cashflow is not None
        and close_preview.net_cashflow is not None
    ):
        return "HIGH"
    return "MEDIUM"


def _confidence_for_unmatched(preview: HistoryLifecyclePreview) -> str:
    if preview.confidence in {"HIGH", "MEDIUM"}:
        return preview.confidence
    if _match_key(preview) is not None:
        return "MEDIUM"
    return "LOW"


def matched_row(
    open_preview: HistoryLifecyclePreview,
    close_preview: HistoryLifecyclePreview,
    strategy: str,
) -> HistoryLifecycleMatchPreview:
    return HistoryLifecycleMatchPreview(
        match_id=0,
        account=open_preview.source_account,
        underlying=open_preview.underlying_symbol,
        expiration=open_preview.expiration,
        strategy=strategy,
        status=MATCHED,
        open_time=open_preview.executed_at,
        close_time=close_preview.executed_at,
        open_order_id=open_preview.order_id,
        close_order_id=close_preview.order_id,
        open_cashflow=open_preview.net_cashflow,
        close_cashflow=close_preview.net_cashflow,
        audit_net_cashflow=_cashflow_sum(open_preview.net_cashflow, close_preview.net_cashflow),
        confidence=_confidence_for_match(open_preview, close_preview),
        reason="one clean OPEN group matched one clean CLOSE group",
        leg_summaries=(
            *_prefixed_leg_summaries("OPEN", open_preview),
            *_prefixed_leg_summaries("CLOSE", close_preview),
        ),
        preview_ids=(open_preview.preview_id, close_preview.preview_id),
    )


def ambiguous_row(
    open_preview: HistoryLifecyclePreview,
    candidates: list[HistoryLifecyclePreview],
    strategy: str,
) -> HistoryLifecycleMatchPreview:
    candidate_orders = ", ".join(str(candidate.order_id or candidate.preview_id) for candidate in candidates)
    return HistoryLifecycleMatchPreview(
        match_id=0,
        account=open_preview.source_account,
        underlying=open_preview.underlying_symbol,
        expiration=open_preview.expiration,
        strategy=strategy,
        status=AMBIGUOUS,
        open_time=open_preview.executed_at,
        close_time=None,
        open_order_id=open_preview.order_id,
        close_order_id=None,
        open_cashflow=open_preview.net_cashflow,
        close_cashflow=None,
        audit_net_cashflow=None,
        confidence="LOW",
        reason=(
            f"multiple compatible CLOSE candidates for open {_preview_context(open_preview, strategy)}: "
            f"{candidate_orders}"
        ),
        leg_summaries=(
            *_prefixed_leg_summaries("OPEN", open_preview),
            *(
                summary
                for candidate in candidates
                for summary in _prefixed_leg_summaries(f"CLOSE CANDIDATE {candidate.order_id or candidate.preview_id}", candidate)
            ),
        ),
        preview_ids=(open_preview.preview_id, *(candidate.preview_id for candidate in candidates)),
    )


def unmatched_open_row(open_preview: HistoryLifecyclePreview, strategy: str) -> HistoryLifecycleMatchPreview:
    return HistoryLifecycleMatchPreview(
        match_id=0,
        account=open_preview.source_account,
        underlying=open_preview.underlying_symbol,
        expiration=open_preview.expiration,
        strategy=strategy,
        status=OPEN_UNMATCHED,
        open_time=open_preview.executed_at,
        close_time=None,
        open_order_id=open_preview.order_id,
        close_order_id=None,
        open_cashflow=open_preview.net_cashflow,
        close_cashflow=None,
        audit_net_cashflow=None,
        confidence=_confidence_for_unmatched(open_preview),
        reason=(
            f"no compatible later CLOSE group found for open {_preview_context(open_preview, strategy)}; "
            "expected same account, underlying, expiration, strategy, quantities, and inverted sides after the open time"
        ),
        leg_summaries=open_preview.leg_summaries,
        preview_ids=(open_preview.preview_id,),
    )


def unmatched_close_row(close_preview: HistoryLifecyclePreview, strategy: str) -> HistoryLifecycleMatchPreview:
    return HistoryLifecycleMatchPreview(
        match_id=0,
        account=close_preview.source_account,
        underlying=close_preview.underlying_symbol,
        expiration=close_preview.expiration,
        strategy=strategy,
        status=CLOSE_UNMATCHED,
        open_time=None,
        close_time=close_preview.executed_at,
        open_order_id=None,
        close_order_id=close_preview.order_id,
        open_cashflow=None,
        close_cashflow=close_preview.net_cashflow,
        audit_net_cashflow=None,
        confidence=_confidence_for_unmatched(close_preview),
        reason=(
            f"no compatible earlier OPEN group found for close {_preview_context(close_preview, strategy)}; "
            "expected same account, underlying, expiration, strategy, quantities, and inverted sides before the close time"
        ),
        leg_summaries=close_preview.leg_summaries,
        preview_ids=(close_preview.preview_id,),
    )


def possible_adjustment_row(preview: HistoryLifecyclePreview) -> HistoryLifecycleMatchPreview:
    return HistoryLifecycleMatchPreview(
        match_id=0,
        account=preview.source_account,
        underlying=preview.underlying_symbol,
        expiration=preview.expiration,
        strategy=preview.strategy_preview,
        status=POSSIBLE_ADJUSTMENT,
        open_time=preview.executed_at,
        close_time=preview.executed_at,
        open_order_id=preview.order_id,
        close_order_id=preview.order_id,
        open_cashflow=None,
        close_cashflow=None,
        audit_net_cashflow=preview.net_cashflow,
        confidence="LOW",
        reason=f"{preview.reason}; mixed opening and closing legs in one order",
        leg_summaries=preview.leg_summaries,
        preview_ids=(preview.preview_id,),
    )


def ignored_low_confidence_row(preview: HistoryLifecyclePreview) -> HistoryLifecycleMatchPreview:
    return HistoryLifecycleMatchPreview(
        match_id=0,
        account=preview.source_account,
        underlying=preview.underlying_symbol,
        expiration=preview.expiration,
        strategy=preview.strategy_preview,
        status=IGNORED_LOW_CONFIDENCE,
        open_time=preview.executed_at if preview.opened_or_closed == "OPEN" else None,
        close_time=preview.executed_at if preview.opened_or_closed == "CLOSE" else None,
        open_order_id=preview.order_id if preview.opened_or_closed == "OPEN" else None,
        close_order_id=preview.order_id if preview.opened_or_closed == "CLOSE" else None,
        open_cashflow=preview.net_cashflow if preview.opened_or_closed == "OPEN" else None,
        close_cashflow=preview.net_cashflow if preview.opened_or_closed == "CLOSE" else None,
        audit_net_cashflow=None,
        confidence="LOW",
        reason=f"not matchable: {matchability_issue(preview) or preview.reason}",
        leg_summaries=preview.leg_summaries,
        preview_ids=(preview.preview_id,),
    )


def _row_sort_key(row: HistoryLifecycleMatchPreview) -> tuple[str, str, str, str, str]:
    first_time = row.open_time or row.close_time or ""
    return (first_time, row.account, row.underlying or "", row.expiration or "", row.status)


def _with_match_ids(rows: Iterable[HistoryLifecycleMatchPreview]) -> list[HistoryLifecycleMatchPreview]:
    sorted_rows = sorted(rows, key=_row_sort_key)
    return [replace(row, match_id=index) for index, row in enumerate(sorted_rows, start=1)]


def _low_confidence_reasons(rows: Iterable[HistoryLifecycleMatchPreview]) -> tuple[str, ...]:
    return tuple(
        f"{row.status} {row.open_order_id or row.close_order_id or ''}: {row.reason}".strip()
        for row in rows
        if row.confidence == "LOW"
    )


def build_history_lifecycle_match_audit(
    previews: Iterable[HistoryLifecyclePreview],
) -> HistoryLifecycleMatchAudit:
    all_previews = list(previews)
    clean_opens = [preview for preview in all_previews if preview.opened_or_closed == "OPEN" and _clean_matchable(preview)]
    clean_closes = [preview for preview in all_previews if preview.opened_or_closed == "CLOSE" and _clean_matchable(preview)]
    mixed_groups = [preview for preview in all_previews if preview.opened_or_closed == "MIXED"]
    ignored_groups = [
        preview
        for preview in all_previews
        if preview.opened_or_closed in {"OPEN", "CLOSE"} and not _clean_matchable(preview)
    ]

    closes_by_key: dict[tuple[str, str, str, str, tuple[MatchLegSignature, ...]], list[HistoryLifecyclePreview]] = defaultdict(list)
    for close_preview in clean_closes:
        key = _match_key(close_preview)
        if key is not None:
            closes_by_key[key].append(close_preview)

    open_candidates: dict[int, list[HistoryLifecyclePreview]] = {}
    close_to_open_ids: dict[int, list[int]] = defaultdict(list)
    for open_preview in clean_opens:
        key = _match_key(open_preview)
        candidates = [
            close_preview
            for close_preview in closes_by_key.get(key, [])
            if _close_after_open(open_preview, close_preview)
        ]
        candidates = sorted(candidates, key=lambda preview: preview.executed_at or "")
        open_candidates[open_preview.preview_id] = candidates
        for close_preview in candidates:
            close_to_open_ids[close_preview.preview_id].append(open_preview.preview_id)

    rows: list[HistoryLifecycleMatchPreview] = []
    consumed_close_ids: set[int] = set()
    for open_preview in sorted(clean_opens, key=lambda preview: preview.executed_at or ""):
        strategy = preview_match_strategy(open_preview)
        candidates = open_candidates.get(open_preview.preview_id, [])
        one_to_one = (
            len(candidates) == 1
            and len(close_to_open_ids.get(candidates[0].preview_id, [])) == 1
            and candidates[0].preview_id not in consumed_close_ids
        )
        if one_to_one:
            close_preview = candidates[0]
            rows.append(matched_row(open_preview, close_preview, strategy))
            consumed_close_ids.add(close_preview.preview_id)
        elif candidates:
            rows.append(ambiguous_row(open_preview, candidates, strategy))
            consumed_close_ids.update(candidate.preview_id for candidate in candidates)
        else:
            rows.append(unmatched_open_row(open_preview, strategy))

    for close_preview in sorted(clean_closes, key=lambda preview: preview.executed_at or ""):
        if close_preview.preview_id in consumed_close_ids:
            continue
        rows.append(unmatched_close_row(close_preview, preview_match_strategy(close_preview)))

    rows.extend(possible_adjustment_row(preview) for preview in mixed_groups)
    rows.extend(ignored_low_confidence_row(preview) for preview in ignored_groups)
    rows = _with_match_ids(rows)
    counts = Counter(row.status for row in rows)
    summary = HistoryLifecycleMatchSummary(
        preview_groups_read=len(all_previews),
        clean_open_groups=len(clean_opens),
        clean_close_groups=len(clean_closes),
        matched_lifecycles=counts[MATCHED],
        unmatched_opens=counts[OPEN_UNMATCHED],
        unmatched_closes=counts[CLOSE_UNMATCHED],
        possible_adjustments=counts[POSSIBLE_ADJUSTMENT],
        ambiguous_groups=counts[AMBIGUOUS],
        ignored_low_confidence=counts[IGNORED_LOW_CONFIDENCE],
        low_confidence_reasons=_low_confidence_reasons(rows),
    )
    return HistoryLifecycleMatchAudit(rows=rows, summary=summary)


def normalize_match_status_filter(status: str | None) -> str | None:
    normalized = _norm(status)
    if normalized == "OPEN_MATCHED":
        return MATCHED
    return normalized or None
