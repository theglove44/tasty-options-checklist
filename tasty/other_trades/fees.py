"""Verify complete opening and closing order fills before attributing fees."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import isfinite
from typing import NamedTuple

from journal.csv_evidence import amount, order_references as _order_references
from journal.models import JournalTrade, NormalizedHistoryFill
from tasty.history_normalization import NORMALIZED
from tasty.other_trades.rows import history_close_time_key, zero_dte_display_symbol

FEE_FIELDS = ("commission", "clearing_fees", "regulatory_fees", "proprietary_index_option_fees")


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


def _verified_match(
    trade: JournalTrade,
    legs: list[dict],
    opening: list[NormalizedHistoryFill],
    closing: list[NormalizedHistoryFill],
    split_opening: bool,
) -> FeeMatch:
    contracts = _contracts(trade, legs)
    fill_rows = opening + closing
    if (
        not contracts or not opening or not closing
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
            if symbol and symbol != "".join((fill.occ_symbol or fill.symbol or "").upper().split()):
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
        if quantities != {key: qty * direction for key, (qty, _, _) in contracts.items()}:
            return FeeMatch()
        cashflows.append(round(cashflow, 2))
        timestamps.append(times)

    close_time = max(timestamps[1]) if split_opening else min(timestamps[1])
    if (
        min(timestamps[0]) != history_close_time_key(trade.opened_at)
        or close_time != history_close_time_key(trade.closed_at)
        or max(timestamps[0]) > min(timestamps[1])
        or round(sum(cashflows), 2) != round(trade.realised_pnl, 2)
        or any(
            stored is not None and calculated != round(stored, 2)
            for calculated, stored in zip(cashflows, (trade.net_opening_cashflow, trade.net_closing_cashflow))
        )
    ):
        return FeeMatch()

    ordered_fills = tuple(sorted(fill_rows, key=lambda fill: (history_close_time_key(fill.executed_at), fill.raw_id)))
    if any(
        (value := getattr(fill, field)) is None or not isfinite(value)
        for fill in ordered_fills for field in FEE_FIELDS
    ):
        return FeeMatch("fees_incomplete", ordered_fills)

    # Normalized fees store broker amounts without their debit/credit effect.
    fees = {field: round(sum(abs(getattr(fill, field)) for fill in ordered_fills), 2) for field in FEE_FIELDS}
    return FeeMatch("verified", ordered_fills, {**fees, "total": round(sum(fees.values()), 2)})


def match_trade_fees(
    trades: list[JournalTrade],
    legs_by_trade: dict[str, list[dict]],
    fills: list[NormalizedHistoryFill],
    *,
    claimants: list[JournalTrade] | None = None,
) -> dict[str, FeeMatch]:
    """Match explicit broker order references and give each order at most one owner."""
    orders = defaultdict(list)
    for fill in fills:
        if fill.order_id:
            orders[fill.source_account, fill.order_id].append(fill)

    claimants = trades if claimants is None else claimants
    references = {trade.trade_id: _order_references(trade) for trade in claimants}
    claims = Counter(
        (trade.source_account, order)
        for trade in claimants
        if (reference := references[trade.trade_id])
        for order in (*reference[0], *reference[1])
    )
    matches = {}
    for trade in trades:
        reference = references[trade.trade_id]
        if (
            not trade.source_account or not reference or trade.status != "CLOSED"
            or trade.realised_pnl_source != "FILL_RECONCILED"
            or trade.realised_pnl is None or not isfinite(trade.realised_pnl)
            or any(claims[trade.source_account, order] != 1 for order in (*reference[0], *reference[1]))
        ):
            continue
        opening, closing = (
            [fill for order in ids for fill in orders[trade.source_account, order]]
            for ids in reference
        )
        if any(not orders[trade.source_account, order] for order in (*reference[0], *reference[1])):
            continue
        matches[trade.trade_id] = _verified_match(
            trade, legs_by_trade[trade.trade_id], opening, closing, len(reference[0]) > 1,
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
