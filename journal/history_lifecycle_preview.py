from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Iterable

from .models import NormalizedHistoryFill


@dataclass(frozen=True)
class HistoryLifecycleGroupKey:
    source_account: str
    order_id: str | None
    executed_at: str | None
    underlying_symbol: str | None
    expiration: str | None


@dataclass(frozen=True)
class HistoryLifecycleLeg:
    side: str
    open_close: str
    option_type: str
    strike: float | None
    quantity: float | None


@dataclass(frozen=True)
class HistoryLifecyclePreview:
    preview_id: int
    source_account: str
    opened_or_closed: str
    executed_at: str | None
    underlying_symbol: str | None
    expiration: str | None
    strategy_preview: str
    legs: str
    leg_count: int
    leg_summaries: tuple[str, ...]
    leg_details: tuple[HistoryLifecycleLeg, ...]
    order_id: str | None
    gross_cashflow: float | None
    net_cashflow: float | None
    confidence: str
    reason: str


def _norm(value: str | None) -> str:
    return str(value or "").strip().upper()


def _option_type(fill: NormalizedHistoryFill) -> str:
    return str(fill.option_type or "").strip().lower()


def _sort_key(fill: NormalizedHistoryFill) -> tuple[str, float, str]:
    option_rank = {"put": "0", "call": "1"}.get(_option_type(fill), "2")
    return (option_rank, float(fill.strike or 0.0), _norm(fill.side))


def _summary_sort_key(fill: NormalizedHistoryFill) -> tuple[int, int, float, str]:
    open_close_rank = {"OPEN": 0, "CLOSE": 1}.get(_norm(fill.open_close), 2)
    option_type = _option_type(fill)
    option_rank = {"put": 0, "call": 1}.get(option_type, 2)
    strike = float(fill.strike or 0.0)
    vertical_strike = -strike if option_type == "put" else strike
    return (open_close_rank, option_rank, vertical_strike, _norm(fill.side))


def _money_sum(values: Iterable[float | None]) -> float | None:
    items = list(values)
    if not items or any(value is None for value in items):
        return None
    return round(sum(float(value or 0.0) for value in items), 2)


def fill_group_key(fill: NormalizedHistoryFill) -> HistoryLifecycleGroupKey:
    return HistoryLifecycleGroupKey(
        source_account=fill.source_account,
        order_id=fill.order_id,
        executed_at=fill.executed_at,
        underlying_symbol=fill.underlying_symbol,
        expiration=fill.expiration,
    )


def group_normalized_history_fills(
    fills: Iterable[NormalizedHistoryFill],
) -> dict[HistoryLifecycleGroupKey, list[NormalizedHistoryFill]]:
    groups: dict[HistoryLifecycleGroupKey, list[NormalizedHistoryFill]] = defaultdict(list)
    for fill in fills:
        if fill.normalization_status != "NORMALIZED":
            continue
        groups[fill_group_key(fill)].append(fill)
    return dict(groups)


def opened_or_closed(fills: list[NormalizedHistoryFill]) -> str:
    states = {_norm(fill.open_close) for fill in fills if fill.open_close}
    if states == {"OPEN"}:
        return "OPEN"
    if states == {"CLOSE"}:
        return "CLOSE"
    return "MIXED"


def leg_text(fill: NormalizedHistoryFill) -> str:
    side = _norm(fill.side) or "?"
    option_type = "C" if _option_type(fill) == "call" else "P" if _option_type(fill) == "put" else "?"
    strike = f"{fill.strike:g}" if fill.strike is not None else "?"
    quantity = f"x{abs(fill.quantity):g}" if fill.quantity is not None else "x?"
    return f"{side} {strike}{option_type} {quantity}"


def leg_summary_text(fill: NormalizedHistoryFill) -> str:
    side = _norm(fill.side) or "?"
    open_close = _norm(fill.open_close) or "?"
    option_type = _option_type(fill) or "?"
    strike = f"{fill.strike:g}" if fill.strike is not None else "?"
    quantity = f" x{abs(fill.quantity):g}" if fill.quantity not in {None, 1, 1.0} else ""
    return f"{side} {open_close} {strike} {option_type}{quantity}"


def legs_text(fills: list[NormalizedHistoryFill]) -> str:
    return " / ".join(leg_text(fill) for fill in sorted(fills, key=_sort_key))


def leg_summaries_text(fills: list[NormalizedHistoryFill]) -> tuple[str, ...]:
    return tuple(leg_summary_text(fill) for fill in sorted(fills, key=_summary_sort_key))


def lifecycle_leg(fill: NormalizedHistoryFill) -> HistoryLifecycleLeg:
    return HistoryLifecycleLeg(
        side=_norm(fill.side),
        open_close=_norm(fill.open_close),
        option_type=_option_type(fill),
        strike=fill.strike,
        quantity=fill.quantity,
    )


def lifecycle_legs(fills: list[NormalizedHistoryFill]) -> tuple[HistoryLifecycleLeg, ...]:
    return tuple(lifecycle_leg(fill) for fill in sorted(fills, key=_summary_sort_key))


def _single_strategy(fill: NormalizedHistoryFill, group_state: str) -> str | None:
    if group_state != "OPEN":
        return None
    side = _norm(fill.side)
    option_type = _option_type(fill)
    if side == "BUY" and option_type == "call":
        return "single long call"
    if side == "BUY" and option_type == "put":
        return "single long put"
    if side == "SELL" and option_type == "call":
        return "single short call"
    if side == "SELL" and option_type == "put":
        return "single short put"
    return None


def _two_leg_strategy(fills: list[NormalizedHistoryFill]) -> str | None:
    if len(fills) != 2:
        return None
    left, right = sorted(fills, key=lambda fill: float(fill.strike or 0.0))
    if left.strike is None or right.strike is None or left.strike == right.strike:
        return None
    option_type = _option_type(left)
    if option_type != _option_type(right) or option_type not in {"put", "call"}:
        return None
    lower_side = _norm(left.side)
    higher_side = _norm(right.side)
    if option_type == "put":
        if higher_side == "SELL" and lower_side == "BUY":
            return "put credit spread"
        if higher_side == "BUY" and lower_side == "SELL":
            return "put debit spread"
    if option_type == "call":
        if lower_side == "SELL" and higher_side == "BUY":
            return "call credit spread"
        if lower_side == "BUY" and higher_side == "SELL":
            return "call debit spread"
    return None


def _iron_fly(fills: list[NormalizedHistoryFill]) -> bool:
    puts = [fill for fill in fills if _option_type(fill) == "put"]
    calls = [fill for fill in fills if _option_type(fill) == "call"]
    if len(puts) != 2 or len(calls) != 2:
        return False
    short_puts = [fill for fill in puts if _norm(fill.side) == "SELL"]
    short_calls = [fill for fill in calls if _norm(fill.side) == "SELL"]
    long_puts = [fill for fill in puts if _norm(fill.side) == "BUY"]
    long_calls = [fill for fill in calls if _norm(fill.side) == "BUY"]
    if len(short_puts) != 1 or len(short_calls) != 1 or len(long_puts) != 1 or len(long_calls) != 1:
        return False
    short_put = short_puts[0]
    short_call = short_calls[0]
    long_put = long_puts[0]
    long_call = long_calls[0]
    return (
        short_put.strike is not None
        and short_call.strike is not None
        and long_put.strike is not None
        and long_call.strike is not None
        and short_put.strike == short_call.strike
        and long_put.strike < short_put.strike < long_call.strike
    )


def _four_leg_strategy(fills: list[NormalizedHistoryFill]) -> str | None:
    if len(fills) != 4:
        return None
    if _iron_fly(fills):
        return "iron fly"
    puts = [fill for fill in fills if _option_type(fill) == "put"]
    calls = [fill for fill in fills if _option_type(fill) == "call"]
    if len(puts) == 2 and len(calls) == 2:
        put_strategy = _two_leg_strategy(puts)
        call_strategy = _two_leg_strategy(calls)
        if put_strategy == "put credit spread" and call_strategy == "call credit spread":
            return "iron condor"
    return None


def classify_strategy(fills: list[NormalizedHistoryFill], group_state: str) -> tuple[str, str]:
    if len(fills) == 1:
        strategy = _single_strategy(fills[0], group_state)
        if strategy:
            return strategy, "clean single-leg opening order"
    if len(fills) == 2:
        strategy = _two_leg_strategy(fills)
        if strategy:
            return strategy, "clean two-leg vertical spread"
    if len(fills) == 4:
        strategy = _four_leg_strategy(fills)
        if strategy:
            return strategy, "clean four-leg defined-risk structure"
    return "unknown complex", "unsupported or ambiguous leg structure"


def confidence_for_group(
    key: HistoryLifecycleGroupKey,
    fills: list[NormalizedHistoryFill],
    group_state: str,
    strategy: str,
) -> tuple[str, str]:
    missing_group_fields = []
    if not key.source_account:
        missing_group_fields.append("source_account")
    if not key.order_id:
        missing_group_fields.append("order_id")
    if not key.executed_at:
        missing_group_fields.append("executed_at")
    if not key.underlying_symbol:
        missing_group_fields.append("underlying_symbol")
    if not key.expiration:
        missing_group_fields.append("expiration")
    missing_leg_fields = [
        "leg"
        for fill in fills
        if fill.side is None or fill.open_close is None or fill.option_type is None or fill.strike is None
    ]
    if group_state == "MIXED":
        return "LOW", "mixed OPEN/CLOSE legs"
    if missing_group_fields:
        return "LOW", f"missing group fields: {', '.join(missing_group_fields)}"
    if missing_leg_fields:
        return "LOW", "missing required leg fields"
    if strategy == "unknown complex":
        return "LOW", "unknown complex structure"
    if any(fill.gross_value is None for fill in fills) or any(fill.net_value is None for fill in fills):
        return "MEDIUM", "supported shape with missing cashflow values"
    return "HIGH", "supported shape with consistent order fields"


def build_history_lifecycle_previews(
    fills: Iterable[NormalizedHistoryFill],
) -> list[HistoryLifecyclePreview]:
    groups = group_normalized_history_fills(fills)
    previews: list[HistoryLifecyclePreview] = []
    sorted_groups = sorted(
        groups.items(),
        key=lambda item: (
            item[0].executed_at or "",
            item[0].source_account,
            item[0].order_id or "",
            item[0].underlying_symbol or "",
            item[0].expiration or "",
        ),
    )
    for index, (key, group_fills) in enumerate(sorted_groups, start=1):
        ordered_fills = sorted(group_fills, key=_sort_key)
        group_state = opened_or_closed(ordered_fills)
        strategy, strategy_reason = classify_strategy(ordered_fills, group_state)
        confidence, confidence_reason = confidence_for_group(key, ordered_fills, group_state, strategy)
        reason = strategy_reason if confidence == "HIGH" else confidence_reason
        previews.append(
            HistoryLifecyclePreview(
                preview_id=index,
                source_account=key.source_account,
                opened_or_closed=group_state,
                executed_at=key.executed_at,
                underlying_symbol=key.underlying_symbol,
                expiration=key.expiration,
                strategy_preview=strategy,
                legs=legs_text(ordered_fills),
                leg_count=len(ordered_fills),
                leg_summaries=leg_summaries_text(ordered_fills),
                leg_details=lifecycle_legs(ordered_fills),
                order_id=key.order_id,
                gross_cashflow=_money_sum(fill.gross_value for fill in ordered_fills),
                net_cashflow=_money_sum(fill.net_value for fill in ordered_fills),
                confidence=confidence,
                reason=reason,
            )
        )
    return previews
