from __future__ import annotations

import csv
import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from journal.models import JournalTrade


DASHBOARD_STRATEGIES = {"put-credit-spread", "call-credit-spread"}
INDEX_SYMBOLS = {"SPX", "SPXW", "RUT", "RUTW"}
DASHBOARD_TIMEZONE = ZoneInfo("Europe/London")
REQUIRED_CSV_COLUMNS = {
    "Date",
    "Sub Type",
    "Action",
    "Symbol",
    "Value",
    "Quantity",
    "Commissions",
    "Fees",
    "Multiplier",
    "Underlying Symbol",
    "Expiration Date",
    "Strike Price",
    "Call or Put",
    "Order #",
    "Total",
}


@dataclass(frozen=True)
class DashboardTransactionLeg:
    executed_at: str
    order_id: str
    action: str
    symbol: str
    underlying: str
    expiration: str
    option_type: str
    strike: float
    quantity: int
    price: float
    cashflow: float
    commissions: float
    fees: float
    total: float


@dataclass(frozen=True)
class DashboardTradeDetail:
    opened_at: str
    closed_at: str | None
    symbol: str
    strategy_type: str
    strikes: str
    entry_order_id: str
    exit_order_id: str | None
    entry_legs: tuple[DashboardTransactionLeg, ...]
    exit_legs: tuple[DashboardTransactionLeg, ...]
    entry_credit: float
    exit_cost: float | None
    exit_credit: float | None
    gross_pnl: float | None
    transaction_costs: float
    net_pnl: float | None
    dashboard_basis_pnl: float | None
    dashboard_basis: str
    dashboard_pnl: float | None
    exit_source: str
    match_status: str
    adjustment_legs: tuple[DashboardTransactionLeg, ...] = ()


def dashboard_trade_card_id(detail: DashboardTradeDetail) -> str:
    identity = "|".join(
        (
            detail.opened_at,
            detail.symbol,
            detail.strategy_type,
            detail.strikes,
            detail.entry_order_id,
        )
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def csv_number(value: object) -> float:
    text = str(value or "0").strip().replace(",", "")
    if text.startswith("(") and text.endswith(")"):
        text = f"-{text[1:-1]}"
    try:
        return float(text)
    except ValueError:
        return 0.0


def csv_date(value: str) -> date | None:
    for pattern in ("%m/%d/%y", "%Y-%m-%d"):
        try:
            return datetime.strptime(value.strip(), pattern).date()
        except ValueError:
            continue
    return None


def csv_datetime(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value.strip())
    except ValueError:
        return None


def normalized_action(row: dict[str, str]) -> str:
    action = str(row.get("Action") or "").strip().upper().replace(" ", "_")
    if action:
        return action
    subtype = str(row.get("Sub Type") or "").strip().upper().replace(" ", "_")
    return subtype


def normalized_index_symbol(value: str) -> str:
    symbol = value.upper()
    if symbol in {"SPX", "SPXW"}:
        return "SPX"
    if symbol in {"RUT", "RUTW"}:
        return "RUT"
    return symbol


def format_strike(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def raw_value(payload: dict[str, object], *keys: str) -> object:
    for key in keys:
        if payload.get(key) is not None:
            return payload[key]
    return None


def parse_option_symbol(symbol: str) -> tuple[str, date, str, float] | None:
    match = re.match(r"^\s*([A-Z./]+)\s+(\d{6})([CP])(\d{8})\s*$", symbol)
    if not match:
        return None
    expiration = date(
        2000 + int(match.group(2)[:2]),
        int(match.group(2)[2:4]),
        int(match.group(2)[4:6]),
    )
    option_type = "call" if match.group(3) == "C" else "put"
    return match.group(1).strip().upper(), expiration, option_type, int(match.group(4)) / 1000


def transaction_leg_from_csv_row(row: dict[str, str]) -> DashboardTransactionLeg | None:
    executed_at = csv_datetime(str(row.get("Date") or ""))
    expiration = csv_date(str(row.get("Expiration Date") or ""))
    action = normalized_action(row)
    subtype = str(row.get("Sub Type") or "").strip().upper().replace(" ", "_").replace("-", "_")
    if subtype == "EXPIRATION":
        action = "EXPIRATION"
    underlying = str(row.get("Underlying Symbol") or row.get("Root Symbol") or "").strip().upper()
    option_type = str(row.get("Call or Put") or "").strip().lower()
    quantity = int(abs(csv_number(row.get("Quantity"))))
    multiplier = abs(csv_number(row.get("Multiplier"))) or 100.0
    cashflow = csv_number(row.get("Value"))
    if (
        executed_at is None
        or expiration is None
        or underlying not in INDEX_SYMBOLS
        or option_type not in {"call", "put"}
        or quantity <= 0
    ):
        return None
    price = round(abs(cashflow) / (quantity * multiplier), 4)
    return DashboardTransactionLeg(
        executed_at=executed_at.isoformat(timespec="seconds"),
        order_id=str(row.get("Order #") or "").strip(),
        action=action,
        symbol=str(row.get("Symbol") or "").strip(),
        underlying=normalized_index_symbol(underlying),
        expiration=expiration.isoformat(),
        option_type=option_type,
        strike=csv_number(row.get("Strike Price")),
        quantity=quantity,
        price=price,
        cashflow=round(cashflow, 2),
        commissions=round(csv_number(row.get("Commissions")), 2),
        fees=round(csv_number(row.get("Fees")), 2),
        total=round(csv_number(row.get("Total")), 2),
    )


def transaction_leg_from_api_record(record: dict[str, object]) -> DashboardTransactionLeg | None:
    payload = record.get("raw", record)
    if not isinstance(payload, dict):
        return None
    symbol = str(raw_value(payload, "symbol", "instrument-symbol", "instrument_symbol") or "")
    parsed_symbol = parse_option_symbol(symbol)
    executed_value = raw_value(payload, "executed-at", "executed_at", "transaction-date", "transaction_date")
    executed_at = csv_datetime(str(executed_value or "").replace("Z", "+00:00"))
    if parsed_symbol is None or executed_at is None:
        return None
    parsed_underlying, expiration, option_type, strike = parsed_symbol
    underlying = str(raw_value(payload, "underlying-symbol", "underlying_symbol") or parsed_underlying).upper()
    subtype_value = raw_value(payload, "transaction-sub-type", "transaction_sub_type")
    subtype = str(subtype_value or "").strip().upper().replace(" ", "_").replace("-", "_")
    action_value = raw_value(payload, "action") or subtype_value
    action = str(action_value or "").strip().upper().replace(" ", "_").replace("-", "_")
    if subtype == "EXPIRATION":
        action = "EXPIRATION"
    quantity = int(abs(csv_number(raw_value(payload, "quantity"))))
    cashflow = csv_number(raw_value(payload, "value"))
    if underlying not in INDEX_SYMBOLS or option_type not in {"call", "put"} or quantity <= 0:
        return None
    if action.startswith("CASH_SETTLED_"):
        price = round(abs(cashflow) / (quantity * 100), 4)
    elif action == "EXPIRATION":
        price = 0.0
    else:
        price = abs(csv_number(raw_value(payload, "price")))
    commission = csv_number(raw_value(payload, "commission"))
    fees = sum(
        csv_number(raw_value(payload, *keys))
        for keys in (
            ("regulatory-fees", "regulatory_fees"),
            ("clearing-fees", "clearing_fees"),
            ("proprietary-index-option-fees", "proprietary_index_option_fees"),
            ("other-charge", "other_charge"),
        )
    )
    order_id = raw_value(
        payload,
        "order-id",
        "order_id",
        "ext-global-order-number",
        "ext_global_order_number",
    )
    net_value = raw_value(payload, "net-value", "net_value")
    return DashboardTransactionLeg(
        executed_at=executed_at.astimezone(DASHBOARD_TIMEZONE).isoformat(timespec="seconds"),
        order_id=str(order_id or "").strip(),
        action=action,
        symbol=symbol,
        underlying=normalized_index_symbol(underlying),
        expiration=expiration.isoformat(),
        option_type=option_type,
        strike=strike,
        quantity=quantity,
        price=round(price, 4),
        cashflow=round(cashflow, 2),
        commissions=round(commission, 2),
        fees=round(fees, 2),
        total=round(csv_number(net_value if net_value is not None else cashflow), 2),
    )


def opening_strategy(legs: list[DashboardTransactionLeg]) -> tuple[str, str] | None:
    if len(legs) != 2 or {leg.action for leg in legs} != {"SELL_TO_OPEN", "BUY_TO_OPEN"}:
        return None
    short_leg = next(leg for leg in legs if leg.action == "SELL_TO_OPEN")
    long_leg = next(leg for leg in legs if leg.action == "BUY_TO_OPEN")
    if (
        short_leg.underlying != long_leg.underlying
        or short_leg.expiration != long_leg.expiration
        or short_leg.option_type != long_leg.option_type
        or short_leg.quantity != long_leg.quantity
    ):
        return None
    if short_leg.option_type == "put" and short_leg.strike > long_leg.strike:
        strategy = "put-credit-spread"
        option_code = "P"
    elif short_leg.option_type == "call" and short_leg.strike < long_leg.strike:
        strategy = "call-credit-spread"
        option_code = "C"
    else:
        return None
    if round(sum(leg.cashflow for leg in legs), 2) <= 0:
        return None
    strikes = f"{format_strike(short_leg.strike)}/{format_strike(long_leg.strike)}{option_code}"
    return strategy, strikes


def leg_identity(leg: DashboardTransactionLeg) -> tuple[str, str, str, float, int]:
    return leg.underlying, leg.expiration, leg.option_type, leg.strike, leg.quantity


def matching_close_group(
    opening_legs: list[DashboardTransactionLeg],
    close_groups: list[list[DashboardTransactionLeg]],
    used_order_ids: set[str],
) -> list[DashboardTransactionLeg] | None:
    opened_at = min(datetime.fromisoformat(leg.executed_at) for leg in opening_legs)
    expected_actions = {
        leg_identity(leg): "BUY_TO_CLOSE" if leg.action == "SELL_TO_OPEN" else "SELL_TO_CLOSE"
        for leg in opening_legs
    }
    for group in close_groups:
        if len(group) != 2 or group[0].order_id in used_order_ids:
            continue
        closed_at = min(datetime.fromisoformat(leg.executed_at) for leg in group)
        if closed_at < opened_at:
            continue
        actual_actions = {leg_identity(leg): leg.action for leg in group}
        if actual_actions == expected_actions:
            return group
    return None


def opening_position_quantities(
    opening_legs: list[DashboardTransactionLeg],
) -> dict[tuple[str, str, str, float], int]:
    quantities: dict[tuple[str, str, str, float], int] = {}
    for leg in opening_legs:
        key = (leg.underlying, leg.expiration, leg.option_type, leg.strike)
        direction = -1 if leg.action == "SELL_TO_OPEN" else 1
        quantities[key] = quantities.get(key, 0) + direction * leg.quantity
    return {key: quantity for key, quantity in quantities.items() if quantity}


def butterfly_adjustment_legs(
    opening_legs: list[DashboardTransactionLeg],
    opening_groups: list[list[DashboardTransactionLeg]],
) -> list[DashboardTransactionLeg]:
    opened_at = min(datetime.fromisoformat(leg.executed_at) for leg in opening_legs)
    for group in opening_groups:
        if group == opening_legs or not group or group[0].order_id == opening_legs[0].order_id:
            continue
        if min(datetime.fromisoformat(leg.executed_at) for leg in group) < opened_at:
            continue
        combined = opening_position_quantities(opening_legs + group)
        keys = sorted(combined, key=lambda item: item[3])
        if len(keys) != 3:
            continue
        first, middle, last = keys
        if (
            first[:3] != middle[:3]
            or middle[:3] != last[:3]
            or first[3] >= middle[3]
            or middle[3] >= last[3]
            or abs((middle[3] - first[3]) - (last[3] - middle[3])) >= 0.001
        ):
            continue
        quantity = combined[first]
        if quantity > 0 and combined[middle] == -2 * quantity and combined[last] == quantity:
            return group
    return []


def matching_settlement_legs(
    opening_legs: list[DashboardTransactionLeg],
    settlements: list[DashboardTransactionLeg],
    used_settlements: set[tuple[str, str, str]],
) -> list[DashboardTransactionLeg] | None:
    matched: list[DashboardTransactionLeg] = []
    for (underlying, expiration, option_type, strike), position_quantity in opening_position_quantities(opening_legs).items():
        expected = {"EXPIRATION"}
        expected.add("CASH_SETTLED_ASSIGNMENT" if position_quantity < 0 else "CASH_SETTLED_EXERCISE")
        remaining = abs(position_quantity)
        for settlement in settlements:
            if (
                settlement.underlying != underlying
                or settlement.expiration != expiration
                or settlement.option_type != option_type
                or abs(settlement.strike - strike) >= 0.001
                or settlement.action not in expected
                or (settlement.executed_at, settlement.symbol, settlement.action) in used_settlements
            ):
                continue
            matched.append(settlement)
            remaining -= settlement.quantity
            if remaining <= 0:
                break
        if remaining > 0:
            return None
    return matched


def journal_trade_key(trade: JournalTrade) -> tuple[str, str, str, str] | None:
    try:
        opened_on = datetime.fromisoformat(trade.opened_at).date().isoformat()
        legs = json.loads(trade.legs_json or "[]")
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    if (
        trade.strategy_type not in DASHBOARD_STRATEGIES
        or trade.symbol.upper() not in INDEX_SYMBOLS
        or trade.dte_at_entry not in {0, None}
        or not isinstance(legs, list)
        or len(legs) != 2
    ):
        return None
    if trade.dte_at_entry is None and trade.expiration != opened_on:
        return None
    return opened_on, normalized_index_symbol(trade.symbol), trade.strategy_type, trade.strikes


def dashboard_trade_details_from_legs(
    legs: list[DashboardTransactionLeg],
    journal_trades: list[JournalTrade],
    start_date: date,
) -> list[DashboardTradeDetail]:
    legs = [leg for leg in legs if datetime.fromisoformat(leg.executed_at).date() >= start_date]

    order_groups: dict[str, list[DashboardTransactionLeg]] = {}
    settlements: list[DashboardTransactionLeg] = []
    for leg in legs:
        if leg.action.startswith("CASH_SETTLED_") or leg.action == "EXPIRATION":
            settlements.append(leg)
        elif leg.order_id:
            order_groups.setdefault(leg.order_id, []).append(leg)
    opening_groups = [
        sorted(group, key=lambda leg: (leg.option_type, leg.strike, leg.action))
        for group in order_groups.values()
        if any(leg.action.endswith("_TO_OPEN") for leg in group)
    ]
    opening_groups.sort(key=lambda group: min(leg.executed_at for leg in group))
    close_groups = [
        sorted(group, key=lambda leg: (leg.option_type, leg.strike, leg.action))
        for group in order_groups.values()
        if any(leg.action.endswith("_TO_CLOSE") for leg in group)
    ]
    close_groups.sort(key=lambda group: min(leg.executed_at for leg in group))

    journal_by_key: dict[tuple[str, str, str, str], list[JournalTrade]] = {}
    for trade in journal_trades:
        key = journal_trade_key(trade)
        if key and date.fromisoformat(key[0]) >= start_date:
            journal_by_key.setdefault(key, []).append(trade)

    details: list[DashboardTradeDetail] = []
    used_close_order_ids: set[str] = set()
    used_settlements: set[tuple[str, str, str]] = set()
    for opening_legs in opening_groups:
        strategy = opening_strategy(opening_legs)
        if strategy is None:
            continue
        strategy_type, strikes = strategy
        opened_at = min(leg.executed_at for leg in opening_legs)
        key = (
            datetime.fromisoformat(opened_at).date().isoformat(),
            opening_legs[0].underlying,
            strategy_type,
            strikes,
        )
        journal_matches = journal_by_key.get(key, [])
        if not journal_matches:
            continue
        journal_trade = journal_matches.pop(0)

        adjustment_legs = butterfly_adjustment_legs(opening_legs, opening_groups)
        lifecycle_opening_legs = opening_legs + adjustment_legs
        exit_legs = matching_close_group(opening_legs, close_groups, used_close_order_ids)
        exit_source = "CLOSING_ORDER"
        exit_order_id: str | None = exit_legs[0].order_id if exit_legs else None
        if exit_legs:
            used_close_order_ids.add(exit_legs[0].order_id)
        if exit_legs is None:
            exit_legs = matching_settlement_legs(lifecycle_opening_legs, settlements, used_settlements)
            if exit_legs:
                exit_source = (
                    "CASH_SETTLEMENT"
                    if any(leg.action.startswith("CASH_SETTLED_") for leg in exit_legs)
                    else "EXPIRATION"
                )
                exit_order_id = exit_source.replace("_", " ")
                used_settlements.update((leg.executed_at, leg.symbol, leg.action) for leg in exit_legs)
            else:
                exit_source = "UNRESOLVED"
                exit_order_id = None

        entry_credit = round(sum(leg.cashflow for leg in opening_legs), 2)
        adjustment_cashflow = round(sum(leg.cashflow for leg in adjustment_legs), 2)
        lifecycle_opening_cashflow = round(entry_credit + adjustment_cashflow, 2)
        closing_cashflow = round(sum(leg.cashflow for leg in exit_legs), 2) if exit_legs else None
        exit_cost = round(abs(closing_cashflow), 2) if closing_cashflow is not None and closing_cashflow < 0 else None
        exit_credit = round(closing_cashflow, 2) if closing_cashflow is not None and closing_cashflow > 0 else None
        gross_pnl = round(lifecycle_opening_cashflow + closing_cashflow, 2) if closing_cashflow is not None else None
        all_legs = lifecycle_opening_legs + (exit_legs or [])
        net_pnl = round(sum(leg.total for leg in all_legs), 2) if exit_legs else None
        transaction_costs = round((gross_pnl or 0.0) - (net_pnl or 0.0), 2) if exit_legs else 0.0
        if closing_cashflow is None:
            dashboard_basis_pnl = None
            dashboard_basis = "UNRESOLVED"
        elif exit_source == "CASH_SETTLEMENT":
            dashboard_basis_pnl = round(lifecycle_opening_cashflow + sum(leg.total for leg in exit_legs), 2)
            dashboard_basis = "ENTRY_GROSS_PLUS_SETTLEMENT_NET"
        else:
            dashboard_basis_pnl = gross_pnl
            dashboard_basis = "GROSS_FILLS"
        dashboard_pnl = journal_trade.realised_pnl
        if dashboard_basis_pnl is None or dashboard_pnl is None:
            match_status = "UNRESOLVED"
        elif abs(dashboard_basis_pnl - dashboard_pnl) < 0.01:
            match_status = "MATCH"
        else:
            match_status = "DIFF"
        details.append(
            DashboardTradeDetail(
                opened_at=opened_at,
                closed_at=max((leg.executed_at for leg in (exit_legs or [])), default=None),
                symbol=opening_legs[0].underlying,
                strategy_type=strategy_type,
                strikes=strikes,
                entry_order_id=opening_legs[0].order_id,
                exit_order_id=exit_order_id,
                entry_legs=tuple(opening_legs),
                exit_legs=tuple(exit_legs or []),
                entry_credit=entry_credit,
                exit_cost=exit_cost,
                exit_credit=exit_credit,
                gross_pnl=gross_pnl,
                transaction_costs=transaction_costs,
                net_pnl=net_pnl,
                dashboard_basis_pnl=dashboard_basis_pnl,
                dashboard_basis=dashboard_basis,
                dashboard_pnl=dashboard_pnl,
                exit_source=exit_source,
                match_status=match_status,
                adjustment_legs=tuple(adjustment_legs),
            )
        )
    return sorted(details, key=lambda detail: (detail.opened_at, detail.symbol, detail.strikes))


def dashboard_trade_details_from_csv(
    path: Path,
    journal_trades: list[JournalTrade],
    start_date: date,
) -> list[DashboardTradeDetail]:
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        missing = REQUIRED_CSV_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"transactions CSV missing columns: {', '.join(sorted(missing))}")
        legs = [leg for row in reader if (leg := transaction_leg_from_csv_row(row)) is not None]
    return dashboard_trade_details_from_legs(legs, journal_trades, start_date)


def dashboard_trade_details_from_api_records(
    records: list[dict[str, object]],
    journal_trades: list[JournalTrade],
    start_date: date,
) -> list[DashboardTradeDetail]:
    legs = [leg for record in records if (leg := transaction_leg_from_api_record(record)) is not None]
    return dashboard_trade_details_from_legs(legs, journal_trades, start_date)


def write_dashboard_trade_detail_cache(path: Path, details: list[DashboardTradeDetail], start_date: date) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": 2,
        "start_date": start_date.isoformat(),
        "trades": [asdict(detail) for detail in details],
    }
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def load_dashboard_trade_detail_cache(path: Path) -> tuple[date | None, list[DashboardTradeDetail]]:
    if not path.exists():
        return None, []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        start_date = date.fromisoformat(str(payload.get("start_date")))
        details = []
        for raw in payload.get("trades", []):
            details.append(
                DashboardTradeDetail(
                    **{
                        **raw,
                        "entry_legs": tuple(DashboardTransactionLeg(**leg) for leg in raw.get("entry_legs", [])),
                        "exit_legs": tuple(DashboardTransactionLeg(**leg) for leg in raw.get("exit_legs", [])),
                        "adjustment_legs": tuple(
                            DashboardTransactionLeg(**leg) for leg in raw.get("adjustment_legs", [])
                        ),
                    }
                )
            )
        return start_date, details
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return None, []


def refresh_dashboard_trade_detail_pnl(
    details: list[DashboardTradeDetail],
    journal_trades: list[JournalTrade],
) -> list[DashboardTradeDetail]:
    pnl_by_key: dict[tuple[str, str, str, str], list[float | None]] = {}
    for trade in journal_trades:
        key = journal_trade_key(trade)
        if key:
            pnl_by_key.setdefault(key, []).append(trade.realised_pnl)
    refreshed: list[DashboardTradeDetail] = []
    for detail in details:
        key = (
            datetime.fromisoformat(detail.opened_at).date().isoformat(),
            detail.symbol,
            detail.strategy_type,
            detail.strikes,
        )
        pnl_matches = pnl_by_key.get(key, [])
        value = pnl_matches.pop(0) if pnl_matches else detail.dashboard_pnl
        if detail.dashboard_basis_pnl is None or value is None:
            status = "UNRESOLVED"
        elif abs(detail.dashboard_basis_pnl - value) < 0.01:
            status = "MATCH"
        else:
            status = "DIFF"
        refreshed.append(replace(detail, dashboard_pnl=value, match_status=status))
    return refreshed
