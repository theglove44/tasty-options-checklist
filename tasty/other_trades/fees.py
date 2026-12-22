"""Verify complete opening and closing order fills before attributing fees."""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isfinite
from typing import NamedTuple

from journal.csv_evidence import amount, order_references as _order_references
from journal.models import JournalTrade, NormalizedHistoryFill
from tasty.history_normalization import NORMALIZED, SETTLEMENT, normalized_label
from tasty.other_trades.rows import history_close_time_key, parse_opened_at, zero_dte_display_symbol

FEE_FIELDS = ("commission", "clearing_fees", "regulatory_fees", "proprietary_index_option_fees")
FEE_SOURCES = {"FILL_RECONCILED", "EXPIRED", "CASH_SETTLED", "CSV_RECONCILED"}
SETTLED_OPENING = re.compile(r"history backfill; open order ([\w.:+-]+); close order (?:expiration|cash-settlement)-")
CSV_OPENING = re.compile(r"history from tastytrade CSV export \([^)]*\); open orders ([\w+, ]+);")
LIFECYCLE_ORDERS = re.compile(r"history lifecycle; orders ([\w+]+);")


class Contract(NamedTuple):
    root: str
    expiration: str
    option_type: str
    strike: float


@dataclass(frozen=True)
class FeeMatch:
    status: str = "unmatched"
    fills: tuple[NormalizedHistoryFill, ...] = ()
    fees: dict[str, float] | None = None


def _contracts(trade: JournalTrade, legs: list[dict]) -> dict[Contract, tuple[int, int, str]]:
    contracts = {}
    for leg in legs:
        try:
            key = Contract(
                zero_dte_display_symbol(str(leg.get("underlying") or trade.symbol)),
                str(leg["expiration"]), str(leg["option_type"]).lower(), float(leg["strike"]),
            )
            quantity, multiplier = int(leg["quantity"]), int(leg["multiplier"])
        except (KeyError, ValueError, TypeError, OverflowError):
            return {}
        if key in contracts or not quantity or multiplier <= 0 or not isfinite(key.strike):
            return {}
        contracts[key] = quantity, multiplier, "".join(str(leg.get("symbol") or "").upper().split())
    return contracts


def parse_legs(raw: str) -> list[dict]:
    try:
        legs = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return legs if isinstance(legs, list) and all(isinstance(leg, dict) for leg in legs) else []


def _occ(symbol: str | None) -> str:
    return "".join((symbol or "").upper().split())


def _settlement_cashflow(
    contracts: dict[Contract, tuple[int, int, str]], rows: list[NormalizedHistoryFill],
) -> tuple[Counter[Contract], float] | None:
    """Count each settled contract once and pair every exercise or assignment with its cash row."""
    removed: Counter[Contract] = Counter()
    unpaired: Counter[tuple[Contract, str]] = Counter()
    cashflow = 0.0
    for row in rows:
        key = Contract(
            zero_dte_display_symbol(row.underlying_symbol or ""),
            row.expiration or "", (row.option_type or "").lower(), row.strike,
        )
        costs = [getattr(row, field) or 0.0 for field in FEE_FIELDS]
        values = (row.quantity, row.gross_value, row.net_value, *costs)
        if key not in contracts or any(value is None or not isfinite(value) for value in values):
            return None
        held, _, symbol = contracts[key]
        # Settlement rows leave unused fee fields empty, so the net value must prove the fees complete.
        if (
            row.quantity <= 0 or (symbol and symbol != _occ(row.symbol))
            or round(row.gross_value - sum(abs(cost) for cost in costs), 2) != round(row.net_value, 2)
        ):
            return None
        kind = normalized_label(row.transaction_sub_type)
        cashflow += row.gross_value
        if kind.startswith("cash settled "):
            unpaired[key, kind.removeprefix("cash settled ")] -= row.quantity
            continue
        if kind != "expiration":
            if (kind == "exercise") != (held > 0):
                return None
            unpaired[key, kind] += row.quantity
        removed[key] += -row.quantity if held > 0 else row.quantity
    return None if any(unpaired.values()) else (removed, cashflow)


def _opened_when(trade: JournalTrade, first_fill: str) -> bool:
    if "T" in trade.opened_at or " " in trade.opened_at:
        return first_fill == history_close_time_key(trade.opened_at)
    # Sync stamps a bare first-seen date, which can be later than the fill.
    first_seen = parse_opened_at(trade.opened_at)
    return first_seen is not None and first_fill[:10] <= first_seen.date().isoformat()


def _verified_match(
    trade: JournalTrade,
    legs: list[dict],
    opening: list[NormalizedHistoryFill],
    closing: list[NormalizedHistoryFill],
    settlements: list[NormalizedHistoryFill],
    closes_on_last_fill: bool,
    lifecycle: bool = False,
) -> FeeMatch:
    contracts = _contracts(trade, legs)
    fill_rows = opening + closing + settlements
    if (
        not contracts or not opening or not (closing or settlements)
        or len({fill.raw_id for fill in fill_rows}) != len(fill_rows)
        or len({fill.external_id for fill in fill_rows if fill.external_id})
        != sum(bool(fill.external_id) for fill in fill_rows)
    ):
        return FeeMatch()

    cashflows = []
    timestamps = []
    for phase, fills, direction in (("OPEN", opening, 1), ("CLOSE", closing, -1)):
        quantities: Counter[Contract] = Counter()
        cashflow = 0.0
        times = []
        for fill in fills:
            key = Contract(
                zero_dte_display_symbol(fill.underlying_symbol or ""),
                fill.expiration or "", (fill.option_type or "").lower(), fill.strike,
            )
            timestamp = history_close_time_key(fill.executed_at)
            if (
                key not in contracts or fill.normalization_status != NORMALIZED
                or fill.open_close != phase or fill.side not in {"BUY", "SELL"}
                or not fill.executed_at or "T" not in fill.executed_at or timestamp is None
                or fill.quantity is None or not isfinite(fill.quantity) or fill.quantity <= 0
                or fill.price is None or not isfinite(fill.price) or fill.price < 0
            ):
                return FeeMatch()
            expected_quantity, multiplier, symbol = contracts[key]
            if symbol and symbol != _occ(fill.occ_symbol or fill.symbol):
                return FeeMatch()
            signed_quantity = fill.quantity if fill.side == "BUY" else -fill.quantity
            if signed_quantity * expected_quantity * direction <= 0:
                return FeeMatch()
            quantities[key] += signed_quantity
            value = signed_quantity * fill.price * multiplier
            if not isfinite(value) or (
                fill.gross_value is not None and round(abs(value), 2) != round(abs(fill.gross_value), 2)
            ):
                return FeeMatch()
            cashflow -= value
            times.append(timestamp)
        if phase == "CLOSE" and settlements:
            settled = _settlement_cashflow(contracts, settlements)
            settled_times = [history_close_time_key(row.executed_at) for row in settlements]
            if settled is None or None in settled_times:
                return FeeMatch()
            quantities.update(settled[0])
            cashflow += settled[1]
            times.extend(settled_times)
        if quantities != {key: qty * direction for key, (qty, _, _) in contracts.items()}:
            return FeeMatch()
        cashflows.append(round(cashflow, 2))
        timestamps.append(times)

    close_time = max(timestamps[1]) if closes_on_last_fill else min(timestamps[1])
    if (
        not _opened_when(trade, min(timestamps[0]))
        or close_time != history_close_time_key(trade.closed_at)
        or (max(timestamps[0]) > min(timestamps[1]) and not lifecycle)
        or round(sum(cashflows), 2) != round(trade.realised_pnl, 2)
        # A lifecycle stores its first order's opening cashflow, not the total across its rolls.
        or not lifecycle and any(
            stored is not None and calculated != round(stored, 2)
            for calculated, stored in zip(cashflows, (trade.net_opening_cashflow, trade.net_closing_cashflow))
        )
    ):
        return FeeMatch()

    ordered_fills = tuple(sorted(fill_rows, key=lambda fill: (history_close_time_key(fill.executed_at), fill.raw_id)))
    if any(
        (value := getattr(fill, field)) is None or not isfinite(value)
        for fill in opening + closing for field in FEE_FIELDS
    ):
        return FeeMatch("fees_incomplete", ordered_fills)

    # Normalized fees store broker amounts without their debit/credit effect.
    fees = {field: round(sum(abs(getattr(fill, field) or 0.0) for fill in ordered_fills), 2) for field in FEE_FIELDS}
    return FeeMatch("verified", ordered_fills, {**fees, "total": round(sum(fees.values()), 2)})


def _references(trade: JournalTrade) -> tuple[list[str], list[str]] | None:
    """Return recorded opening and closing orders. Settled trades have no closing order."""
    if trade.realised_pnl_source in {"EXPIRED", "CASH_SETTLED"} and "[HISTORY-BACKFILL]" in trade.tags:
        opened = SETTLED_OPENING.findall(trade.notes)
        return (opened[0].split("+"), []) if len(opened) == 1 else None
    if "[MULTI-ORDER-LIFECYCLE]" in trade.tags:
        orders = LIFECYCLE_ORDERS.findall(trade.notes)
        # Every order can both close old legs and open new ones.
        return (orders[0].split("+"), orders[0].split("+")) if len(orders) == 1 else None
    return _order_references(trade)


def _may_infer(trade: JournalTrade) -> bool:
    # A backfilled trade that lost its order references has unproven provenance.
    return (
        trade.status in {"CLOSED", "EXPIRED"} and trade.realised_pnl_source in FEE_SOURCES
        and ("[HISTORY-BACKFILL]" not in trade.tags or len(CSV_OPENING.findall(trade.notes)) == 1)
    )


def _inferred_fills(
    trade: JournalTrade,
    orders: dict[tuple[str, str], list[NormalizedHistoryFill]],
    by_symbol: dict[tuple[str, str], list[NormalizedHistoryFill]],
) -> dict[str, list[NormalizedHistoryFill]] | None:
    """Find the fills that took a live-synced trade's contracts from flat to flat at its close.

    The result only nominates fills. `_verified_match` still has to prove quantity, cash and time.
    """
    symbols = {_occ(leg.get("symbol")) for leg in parse_legs(trade.legs_json)}
    if not symbols or "" in symbols:
        return None
    rows = [
        (time, fill.raw_id, fill)
        for symbol in symbols for fill in by_symbol.get((trade.source_account, symbol), [])
        if (time := parse_opened_at(fill.executed_at or "")) is not None
    ]
    held: Counter[str] = Counter()
    phases: dict[str, list[NormalizedHistoryFill]] = {"OPEN": [], "CLOSE": []}
    for _, _, fill in sorted(rows, key=lambda row: row[:2]):
        symbol = _occ(fill.symbol)
        if not fill.quantity or normalized_label(fill.transaction_sub_type).startswith("cash settled "):
            continue
        if fill.open_close == SETTLEMENT:
            held[symbol] += -fill.quantity if held[symbol] > 0 else fill.quantity
        elif fill.open_close in phases:
            held[symbol] += fill.quantity if fill.side == "BUY" else -fill.quantity
            phases[fill.open_close].append(fill)
        if any(held.values()):
            continue
        if history_close_time_key(fill.executed_at) == history_close_time_key(trade.closed_at):
            break
        phases = {"OPEN": [], "CLOSE": []}
    else:
        return None
    for phase, fills in phases.items():
        used = {fill.raw_id for fill in fills}
        for order in {fill.order_id for fill in fills}:
            # A roll closes one trade and opens the next in one order. Any other extra leg is unexplained.
            if any(
                fill.raw_id not in used and fill.open_close == phase
                for fill in orders[trade.source_account, order]
            ):
                return None
    recorded = CSV_OPENING.findall(trade.notes)
    if recorded and set(re.findall(r"\w+", recorded[0])) != {fill.order_id for fill in phases["OPEN"]}:
        return None
    return phases


def match_trade_fees(
    trades: list[JournalTrade],
    legs_by_trade: dict[str, list[dict]],
    fills: list[NormalizedHistoryFill],
    *,
    claimants: list[JournalTrade] | None = None,
) -> dict[str, FeeMatch]:
    """Match recorded or uniquely inferred broker orders and give each order at most one owner."""
    orders = defaultdict(list)
    by_symbol = defaultdict(list)
    for fill in fills:
        if fill.order_id:
            orders[fill.source_account, fill.order_id].append(fill)
        if fill.order_id or fill.open_close == SETTLEMENT:
            by_symbol[fill.source_account, _occ(fill.symbol)].append(fill)

    claimants = trades if claimants is None else claimants
    references = {trade.trade_id: _references(trade) for trade in claimants}
    # One order can close a trade and open the next, so each side of an order has its own owner.
    claims = Counter(
        (trade.source_account, order, phase)
        for trade in claimants
        if (reference := references[trade.trade_id])
        for phase, ids in zip(("OPEN", "CLOSE"), reference) for order in ids
    )
    inferred = {
        trade.trade_id: phases
        for trade in claimants
        if not references[trade.trade_id] and _may_infer(trade)
        and (phases := _inferred_fills(trade, orders, by_symbol))
    }
    inferred_claims = Counter(
        fill.raw_id for phases in inferred.values() for rows in phases.values() for fill in rows
    )
    matches = {}
    for trade in trades:
        reference = references[trade.trade_id]
        phases = inferred.get(trade.trade_id)
        if (
            not trade.source_account or not (reference or phases) or trade.status not in {"CLOSED", "EXPIRED"}
            or trade.realised_pnl_source not in FEE_SOURCES
            or trade.realised_pnl is None or not isfinite(trade.realised_pnl)
        ):
            continue
        if reference:
            if any(
                claims[trade.source_account, order, phase] != 1 or not orders[trade.source_account, order]
                for phase, ids in zip(("OPEN", "CLOSE"), reference) for order in ids
            ):
                continue
            opening, closing = (
                [
                    fill for order in ids for fill in orders[trade.source_account, order]
                    # Keep unrecognised rows so that they fail verification.
                    if fill.open_close == phase or fill.open_close not in {"OPEN", "CLOSE"}
                ]
                for phase, ids in zip(("OPEN", "CLOSE"), reference)
            )
        else:
            opening, closing = phases["OPEN"], phases["CLOSE"]
            # An inferred match never takes an order away from a trade that recorded it.
            if any(
                inferred_claims[fill.raw_id] != 1 or claims[trade.source_account, fill.order_id, fill.open_close]
                for fill in opening + closing
            ):
                continue
        settlements = []
        if not (reference and reference[1]):
            # A recorded closing order is the whole close. Otherwise settlement rows can complete it.
            symbols = {_occ(leg.get("symbol")) for leg in legs_by_trade[trade.trade_id]}
            settlements = [
                fill for symbol in symbols for fill in by_symbol.get((trade.source_account, symbol), [])
                if fill.open_close == SETTLEMENT
            ]
        matches[trade.trade_id] = _verified_match(
            trade, legs_by_trade[trade.trade_id], opening, closing, settlements,
            phases is not None or len(reference[0]) > 1,
            lifecycle="[MULTI-ORDER-LIFECYCLE]" in trade.tags,
        )
    return matches


def csv_fee_match(trade: JournalTrade, rows: list[dict]) -> FeeMatch:
    """Broker totals include per-row rounding. The export has no exchange fee breakdown."""
    net = sum(amount(row["Total"]) for row in rows)
    commission = -sum(amount(row["Commissions"]) for row in rows)
    cost = round(trade.realised_pnl - float(net), 2)
    fills = []
    for position, row in enumerate(sorted(rows, key=lambda r: history_close_time_key(r["Date"]))):
        multiplier = int(row["Multiplier"] or 1)
        quantity = int(row["Quantity"])
        price = None
        if row["Type"] == "Trade" and row["Instrument Type"] != "Future":
            price = float(abs(amount(row["Value"])) / (quantity * multiplier))
        fills.append(NormalizedHistoryFill(
            fill_id=None, raw_id=position, source_account=trade.source_account,
            executed_at=row["Date"], symbol=row["Symbol"], order_id=row["Order #"] or None,
            action=row["Sub Type"], quantity=quantity, price=price,
            commission=float(abs(amount(row["Commissions"]))),
            open_close="OPEN" if row["Action"].endswith("OPEN") else "CLOSE",
        ))
    return FeeMatch("verified", tuple(fills), {
        "commission": float(commission), "other_fees": round(cost - float(commission), 2), "total": cost,
    })
