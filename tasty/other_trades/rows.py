from __future__ import annotations

from datetime import date, datetime, timezone
import json
import re

from journal.models import JournalTrade

INDEX_0DTE_DASHBOARD_STRATEGIES = {"put-credit-spread", "call-credit-spread"}
# Index roots whose same-day two-leg spreads have their own importer and dashboard. Their multi-day trades,
# and all XSP trades, are imported and shown with the other trades.
OTHER_TRADES_EXCLUDED_ROOTS = {"SPX", "SPXW", "RUT", "RUTW"}
OTHER_HISTORY_LIFECYCLE_TAG = "[MULTI-ORDER-LIFECYCLE]"
OTHER_HISTORY_COMPONENT_TIMES_NOTE = "lifecycle component close times:"


def parse_opened_at(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            return datetime.combine(date.fromisoformat(value), datetime.min.time(), tzinfo=timezone.utc)
        except ValueError:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def journal_date(value: str | None) -> date | None:
    if not value:
        return None
    parsed = parse_opened_at(value)
    return parsed.date() if parsed else None


def journal_expiration_date(trade: JournalTrade) -> date | None:
    try:
        return date.fromisoformat(str(trade.expiration))
    except ValueError:
        return None


def is_zero_dte_trade(trade: JournalTrade) -> bool:
    if trade.dte_at_entry is not None:
        return int(trade.dte_at_entry) == 0
    opened_on = journal_date(trade.opened_at)
    expiration = journal_expiration_date(trade)
    return opened_on is not None and expiration == opened_on


def calendar_trade_open_date(trade: JournalTrade) -> date | None:
    if not is_zero_dte_trade(trade):
        return None
    return journal_date(trade.opened_at)


def zero_dte_symbol_aliases(symbol: str) -> set[str]:
    target = symbol.upper()
    if target in {"INDEX", "INDICES", "ALL"}:
        return {"SPX", "SPXW", "RUT", "RUTW"}
    if target in {"SPX", "SPXW"}:
        return {"SPX", "SPXW"}
    if target in {"RUT", "RUTW"}:
        return {"RUT", "RUTW"}
    return {target}


def zero_dte_display_symbol(symbol: str) -> str:
    target = symbol.upper()
    if target in {"SPX", "SPXW"}:
        return "SPX"
    if target in {"RUT", "RUTW"}:
        return "RUT"
    return target


def is_index_zero_dte_dashboard_trade(trade: JournalTrade) -> bool:
    if trade.strategy_type not in INDEX_0DTE_DASHBOARD_STRATEGIES:
        return False
    try:
        legs = json.loads(trade.legs_json or "[]")
    except (TypeError, json.JSONDecodeError):
        return False
    return isinstance(legs, list) and len(legs) == 2 and all(isinstance(leg, dict) for leg in legs)


def is_index_zero_dte_dashboard_row(trade: JournalTrade) -> bool:
    """True when the SPX/RUT 0DTE dashboard shows this trade."""
    return (
        trade.symbol.upper() in zero_dte_symbol_aliases("INDEX")
        and calendar_trade_open_date(trade) is not None
        and is_index_zero_dte_dashboard_trade(trade)
    )


def is_other_trades_dashboard_row(trade: JournalTrade) -> bool:
    """Non-index trades, plus index trades the 0DTE dashboard does not show, so every trade appears once."""
    return trade.symbol.upper() not in OTHER_TRADES_EXCLUDED_ROOTS or not is_index_zero_dte_dashboard_row(trade)


def history_close_time_key(value: datetime | str | None) -> str | None:
    parsed = value if isinstance(value, datetime) else parse_opened_at(value or "")
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat(timespec="seconds")


def exact_closed_trade_signature(trade: JournalTrade) -> tuple[str, str, str, int, str, str | None, str, float] | None:
    closed_at = parse_opened_at(trade.closed_at or "")
    if closed_at is None or trade.realised_pnl is None:
        return None
    if closed_at.tzinfo is not None:
        closed_at = closed_at.astimezone(timezone.utc)
    return (
        zero_dte_display_symbol(trade.symbol),
        trade.strategy_type,
        trade.expiration,
        abs(trade.quantity),
        trade.strikes,
        trade.source_account,
        closed_at.isoformat(timespec="seconds"),
        round(float(trade.realised_pnl), 2),
    )


def history_trade_quality(trade: JournalTrade) -> tuple[int, int, int]:
    return (
        int("[HISTORY-BACKFILL]" in trade.tags),
        int("T" in trade.opened_at),
        sum(
            value is not None
            for value in (
                trade.net_opening_cashflow,
                trade.net_closing_cashflow,
                trade.max_risk,
                trade.premium_capture,
            )
        ),
    )


def deduplicate_closed_other_trades(trades: list[JournalTrade]) -> list[JournalTrade]:
    selected: list[JournalTrade] = []
    positions_by_signature: dict[tuple[str, str, str, int, str, str | None, str, float], int] = {}
    for trade in trades:
        signature = exact_closed_trade_signature(trade)
        if signature is None:
            selected.append(trade)
            continue
        existing_position = positions_by_signature.get(signature)
        if existing_position is None:
            positions_by_signature[signature] = len(selected)
            selected.append(trade)
            continue
        if history_trade_quality(trade) > history_trade_quality(selected[existing_position]):
            selected[existing_position] = trade
    return selected


def lifecycle_component_close_times(trade: JournalTrade) -> set[str]:
    if OTHER_HISTORY_LIFECYCLE_TAG not in trade.tags:
        return set()
    marker = re.search(
        rf"{re.escape(OTHER_HISTORY_COMPONENT_TIMES_NOTE)}\s*([^;]+)",
        trade.notes,
    )
    return {value for value in marker.group(1).split(",") if value} if marker else set()


def _fallback_journal_leg_contract_keys(trade: JournalTrade) -> set[tuple[str, date, str, float]]:
    try:
        expiration = date.fromisoformat(trade.expiration)
    except ValueError:
        return set()
    if trade.strategy_type in {"long-call", "short-call", "long-put", "short-put"}:
        strike_match = re.search(r"\d+(?:\.\d+)?", trade.strikes)
        if not strike_match:
            return set()
        option_type = "call" if "call" in trade.strategy_type else "put"
        return {(trade.symbol.upper(), expiration, option_type, round(float(strike_match.group(0)), 3))}
    keys: set[tuple[str, date, str, float]] = set()
    for part in trade.strikes.split():
        side = "call" if part.endswith("C") else "put" if part.endswith("P") else ""
        if not side:
            continue
        strikes = [float(value) for value in re.findall(r"\d+(?:\.\d+)?", part)]
        if len(strikes) != 2:
            continue
        keys.add((trade.symbol.upper(), expiration, side, round(strikes[0], 3)))
        keys.add((trade.symbol.upper(), expiration, side, round(strikes[1], 3)))
    return keys


def journal_leg_contract_keys(trade: JournalTrade) -> set[tuple[str, date, str, float]]:
    try:
        raw_legs = json.loads(trade.legs_json or "[]")
    except json.JSONDecodeError:
        return set()
    keys: set[tuple[str, date, str, float]] = set()
    for raw in raw_legs if isinstance(raw_legs, list) else []:
        try:
            expiration = date.fromisoformat(str(raw["expiration"]))
            strike = float(raw.get("strike"))
            int(raw.get("quantity"))
            if raw.get("average_open_price") is not None:
                float(raw["average_open_price"])
            if raw.get("multiplier") is not None:
                int(raw["multiplier"])
            keys.add(
                (
                    str(raw.get("underlying") or trade.symbol).upper(),
                    expiration,
                    str(raw.get("option_type") or "").lower(),
                    round(strike, 3),
                )
            )
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return keys if keys else _fallback_journal_leg_contract_keys(trade)


def is_replaced_lifecycle_component(trade: JournalTrade, lifecycle: JournalTrade) -> bool:
    if trade.trade_id == lifecycle.trade_id or trade.symbol.upper() != lifecycle.symbol.upper():
        return False
    if trade.source_account != lifecycle.source_account or trade.status not in {"CLOSED", "EXPIRED"}:
        return False
    closed_at = history_close_time_key(trade.closed_at)
    if closed_at not in lifecycle_component_close_times(lifecycle):
        return False
    trade_legs = journal_leg_contract_keys(trade)
    lifecycle_legs = journal_leg_contract_keys(lifecycle)
    return bool(trade_legs) and trade_legs.issubset(lifecycle_legs)


def verified_lifecycle_components(
    lifecycle: JournalTrade,
    trades: list[JournalTrade],
) -> list[JournalTrade]:
    components = [
        trade
        for trade in trades
        if is_replaced_lifecycle_component(trade, lifecycle)
    ]
    if len(components) < 2 or lifecycle.realised_pnl is None:
        return []
    if any(trade.realised_pnl is None for trade in components):
        return []
    component_pnl = round(sum(float(trade.realised_pnl) for trade in components), 2)
    return components if component_pnl == round(float(lifecycle.realised_pnl), 2) else []


def other_trades_rows(trades: list[JournalTrade], account: str | None = None) -> list[JournalTrade]:
    rows = [
        trade
        for trade in trades
        if is_other_trades_dashboard_row(trade)
        and (account is None or trade.source_account == account)
    ]
    rows = deduplicate_closed_other_trades(rows)
    lifecycle_components = {
        lifecycle.trade_id: verified_lifecycle_components(lifecycle, rows)
        for lifecycle in rows
        if OTHER_HISTORY_LIFECYCLE_TAG in lifecycle.tags
    }
    verified_lifecycle_ids = {
        trade_id for trade_id, components in lifecycle_components.items() if components
    }
    replaced_component_ids = {
        component.trade_id
        for trade_id, components in lifecycle_components.items()
        if trade_id in verified_lifecycle_ids
        for component in components
    }
    # A lifecycle with no standalone rows to replace cannot double count, so it is shown as-is.
    standalone_lifecycle_ids = {
        lifecycle.trade_id
        for lifecycle in rows
        if lifecycle.trade_id in lifecycle_components
        and not any(is_replaced_lifecycle_component(trade, lifecycle) for trade in rows)
    }
    rows = [
        trade
        for trade in rows
        if trade.trade_id not in replaced_component_ids
        and (
            OTHER_HISTORY_LIFECYCLE_TAG not in trade.tags
            or trade.trade_id in verified_lifecycle_ids
            or trade.trade_id in standalone_lifecycle_ids
        )
    ]
    return sorted(rows, key=lambda trade: (trade.opened_at, trade.trade_id))


def dashboard_account_for_rows(rows: list[JournalTrade], selected_account: str | None) -> str | None:
    if selected_account:
        return selected_account
    accounts = {trade.source_account for trade in rows}
    return next(iter(accounts)) if len(accounts) == 1 and None not in accounts else None
