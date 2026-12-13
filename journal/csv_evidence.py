"""Keep broker CSV totals separate from the API's itemised fee categories."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from contextlib import closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

from journal.models import JournalTrade


def amount(value: str) -> Decimal:
    result = Decimal(value.replace(",", "") if value != "--" else "0")
    if not result.is_finite():
        raise ValueError("Non-finite CSV amount")
    return result


def contract(symbol: str) -> str:
    return "".join(symbol.upper().split())


def check_rows(trade: JournalTrade, rows: list[dict]) -> None:
    """Require balanced contracts, cash, and paired cash settlements before using net P/L."""
    if not trade.source_account or trade.status not in {"CLOSED", "EXPIRED"} or trade.realised_pnl is None:
        raise ValueError("Expected a completed, account-specific trade")
    inventory = Counter()
    openings = Counter()
    settlements = Counter()
    gross = Decimal(0)
    for row in sorted(rows, key=lambda r: datetime.fromisoformat(r["Date"])):
        symbol = contract(row["Symbol"])
        quantity = int(row["Quantity"])
        value = amount(row["Value"])
        if row["Fees"] in {"--", "", None} or row["Total"] in {"--", "", None}:
            raise ValueError("Missing CSV costs")
        if row["Type"] == "Trade" and row["Commissions"] in {"--", "", None}:
            raise ValueError("Missing CSV commission")
        costs = amount(row["Commissions"]) + amount(row["Fees"])
        if not symbol or quantity <= 0 or row["Currency"] != "USD" or abs(value + costs - amount(row["Total"])) >= Decimal(".005"):
            raise ValueError("Invalid quantity or transaction cash flow")
        gross += value
        kind = row["Sub Type"]
        if kind.startswith("Cash Settled "):
            settlements[symbol, kind.removeprefix("Cash Settled ")] -= quantity
            continue
        action = row["Action"]
        if kind in {"Assignment", "Exercise"}:
            settlements[symbol, kind] += quantity
            action = "BUY_TO_CLOSE" if kind == "Assignment" else "SELL_TO_CLOSE"
        if row["Instrument Type"] == "Future":
            action += "_TO_CLOSE" if inventory[symbol] else "_TO_OPEN"
        if action not in {"BUY_TO_OPEN", "SELL_TO_OPEN", "BUY_TO_CLOSE", "SELL_TO_CLOSE"}:
            raise ValueError("Unknown transaction action")
        units = quantity if action.startswith("BUY") else -quantity
        if action.endswith("OPEN"):
            openings[symbol] += units
        elif units * inventory[symbol] >= 0 or abs(units) > abs(inventory[symbol]):
            raise ValueError("Close does not match inventory")
        inventory[symbol] += units
    if any(inventory.values()) or any(settlements.values()) or gross != Decimal(str(trade.realised_pnl)):
        raise ValueError("Unbalanced trade or inconsistent journal result")
    expected = Counter()
    for leg in json.loads(trade.legs_json):
        expected[contract(leg["symbol"])] += int(leg["quantity"])
    if "[BUTTERFLY-ADJUSTED]" in trade.tags and "[INDEX-0DTE]" in trade.tags:
        # This dashboard tracks the original vertical. Require that exact first
        # order plus a second order producing a 1/-2/1 fly in the same series.
        first = min(rows, key=lambda r: datetime.fromisoformat(r["Date"]))["Order #"]
        initial = Counter()
        for row in rows:
            if row["Order #"] == first and row["Action"].endswith("OPEN"):
                initial[contract(row["Symbol"])] += int(row["Quantity"]) * (1 if row["Action"].startswith("BUY") else -1)
        size = abs(trade.quantity)
        if (initial == expected and len({s[:-8] for s in openings}) == 1
                and [openings[s] for s in sorted(openings)] == [size, -2 * size, size]):
            return
    if not openings or openings != expected:
        raise ValueError("CSV opening contracts do not match journal legs")


def save_evidence(conn: sqlite3.Connection, trade: JournalTrade, rows: list[dict]) -> None:
    check_rows(trade, rows)
    conn.execute("""CREATE TABLE IF NOT EXISTS csv_trade_evidence (
        trade_id TEXT PRIMARY KEY, source_account TEXT NOT NULL, legs_json TEXT NOT NULL,
        gross REAL NOT NULL, opened_at TEXT NOT NULL, closed_at TEXT NOT NULL, rows_json TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS csv_order_owners (
        source_account TEXT NOT NULL, order_id TEXT NOT NULL, trade_id TEXT NOT NULL,
        PRIMARY KEY(source_account, order_id)
    )""")
    conn.execute("DELETE FROM csv_order_owners WHERE trade_id=?", (trade.trade_id,))
    for order in {r["Order #"] for r in rows if r["Order #"]}:
        conn.execute("INSERT INTO csv_order_owners VALUES(?,?,?)", (trade.source_account, order, trade.trade_id))
    conn.execute("INSERT OR REPLACE INTO csv_trade_evidence VALUES(?,?,?,?,?,?,?)", (
        trade.trade_id, trade.source_account, trade.legs_json, trade.realised_pnl,
        trade.opened_at, trade.closed_at, json.dumps(rows, separators=(",", ":")),
    ))


def evidence_rows(conn: sqlite3.Connection) -> dict[str, list[dict]]:
    # Edits or a later re-open invalidate the stored match.
    return {key: json.loads(raw) for key, raw in conn.execute("""
        SELECT e.trade_id, e.rows_json FROM csv_trade_evidence e JOIN trades t USING(trade_id)
        WHERE t.status IN ('CLOSED','EXPIRED') AND t.source_account=e.source_account
          AND t.realised_pnl=e.gross AND t.legs_json=e.legs_json
          AND t.opened_at=e.opened_at AND t.closed_at=e.closed_at
    """)}


def covered_orders(path: Path, account: str | None) -> dict[str, str]:
    if not account or not path.is_file():
        return {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='csv_order_owners'").fetchone():
            return {}
        return dict(conn.execute("""
            SELECT o.order_id, o.trade_id FROM csv_order_owners o JOIN trades t USING(trade_id)
            JOIN csv_trade_evidence e USING(trade_id)
            WHERE e.gross=t.realised_pnl AND e.opened_at=t.opened_at AND e.closed_at=t.closed_at
              AND e.legs_json=t.legs_json AND o.source_account=? AND t.source_account=o.source_account AND t.status IN ('CLOSED','EXPIRED')
        """, (account,)))


BACKFILL_ORDERS = re.compile(
    r"\bhistory backfill; open order ([\w.:-]+(?:\+[\w.:-]+)*); close order ([\w.:-]+(?:\+[\w.:-]+)*)(?=;|$)"
)


def order_references(trade: JournalTrade) -> tuple[list[str], list[str]] | None:
    references = BACKFILL_ORDERS.findall(trade.notes)
    if "[HISTORY-BACKFILL]" not in trade.tags or len(references) != 1:
        return None
    opened, closed = references[0]
    return opened.split("+"), closed.split("+")


def attach_orders(path: Path, account: str, records: list[dict], trades: list[JournalTrade]) -> None:
    """Attach complete, unambiguous CSV evidence. Older exports can lack fee fields."""
    orders = defaultdict(list)
    removals = defaultdict(list)
    for record in records:
        row = record.get("csv_row")
        if not row:
            continue
        if row["Type"] == "Receive Deliver":
            removals[contract(row["Symbol"])].append(row)
        elif row["Order #"]:
            orders[row["Order #"]].append(row)
    with closing(sqlite3.connect(path)) as conn, conn:
        for trade in trades:
            refs = order_references(trade)
            if not refs and trade.realised_pnl_source in {"EXPIRED", "CASH_SETTLED"}:
                # Synthetic settlement IDs may contain spaces from padded OCC symbols.
                opened = re.findall(r"history backfill; open order ([\w.:+-]+); close order (?:expiration|cash-settlement)-", trade.notes)
                if len(opened) == 1 and "[HISTORY-BACKFILL]" in trade.tags:
                    refs = opened[0].split("+"), []
            if not refs and "[MULTI-ORDER-LIFECYCLE]" in trade.tags:
                lifecycle = re.findall(r"history lifecycle; orders ([\w.:+-]+);", trade.notes)
                if len(lifecycle) == 1:
                    refs = lifecycle[0].split("+"), []
            if not refs or trade.source_account != account:
                continue
            opening, closing_ids = refs
            settlement = trade.realised_pnl_source in {"EXPIRED", "CASH_SETTLED"}
            ids = opening if settlement else opening + closing_ids
            if not all(order in orders for order in ids):
                continue
            rows = [row for order in ids for row in orders[order]]
            if settlement:
                symbols = {contract(row["Symbol"]) for row in rows}
                rows.extend(row for symbol in symbols for row in removals[symbol])
            try:
                check_rows(trade, rows)
            except (InvalidOperation, ValueError, KeyError, TypeError):
                continue
            save_evidence(conn, trade, rows)
