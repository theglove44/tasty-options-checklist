from __future__ import annotations

import csv
import dataclasses
import inspect
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any


PER_PAGE = 250

TRANSACTION_CSV_COLUMNS = {
    "Date",
    "Type",
    "Sub Type",
    "Action",
    "Symbol",
    "Instrument Type",
    "Value",
    "Quantity",
    "Average Price",
    "Commissions",
    "Fees",
    "Root Symbol",
    "Underlying Symbol",
    "Order #",
    "Total",
}


def _csv_number(value: Any) -> float:
    text = str(value or "0").strip().replace(",", "")
    if text.startswith("(") and text.endswith(")"):
        text = f"-{text[1:-1]}"
    try:
        return float(text)
    except ValueError:
        return 0.0


def _csv_option_price(row: dict[str, str]) -> float:
    quantity = abs(_csv_number(row.get("Quantity")))
    multiplier = abs(_csv_number(row.get("Multiplier"))) or 100.0
    if quantity == 0:
        return 0.0
    return round(abs(_csv_number(row.get("Value"))) / (quantity * multiplier), 4)


async def _unwrap_sdk(value: Any) -> Any:
    while inspect.isawaitable(value):
        value = await value
    return value


def json_compatible(value: Any) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, Enum):
        return json_compatible(value.value)
    if hasattr(value, "model_dump"):
        return json_compatible(value.model_dump(mode="json", by_alias=True))
    if dataclasses.is_dataclass(value):
        return json_compatible(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(key): json_compatible(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [json_compatible(item) for item in value]
    if isinstance(value, set):
        return [json_compatible(item) for item in sorted(value, key=str)]
    if hasattr(value, "__dict__"):
        return {
            key: json_compatible(item)
            for key, item in vars(value).items()
            if not key.startswith("_") and not callable(item)
        }
    return str(value)


def _raw_value(payload: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = payload.get(key)
        if value is not None:
            return str(value)
    return None


def raw_history_external_id(payload: dict[str, Any]) -> str | None:
    return _raw_value(
        payload,
        "id",
        "transaction-id",
        "transaction_id",
        "ext-global-order-number",
        "ext_global_order_number",
        "order-id",
        "order_id",
    )


def raw_history_transaction_time(payload: dict[str, Any]) -> str | None:
    return _raw_value(
        payload,
        "executed-at",
        "executed_at",
        "transaction-date",
        "transaction_date",
    )


def stock_option_history_records_from_csv(
    path: Path,
    excluded_underlyings: set[str] | None = None,
) -> list[dict[str, Any]]:
    excluded = {symbol.upper() for symbol in (excluded_underlyings or set())}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        missing = TRANSACTION_CSV_COLUMNS - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"transactions CSV missing columns: {', '.join(sorted(missing))}")
        records: list[dict[str, Any]] = []
        for row in reader:
            if str(row.get("Instrument Type") or "").strip().lower() != "equity option":
                continue
            underlying = str(
                row.get("Underlying Symbol") or row.get("Root Symbol") or ""
            ).strip().upper()
            if not underlying or underlying in excluded:
                continue
            records.append(
                {
                    "csv_row": row,
                    "raw": {
                        "transaction-type": row.get("Type"),
                        "transaction-sub-type": row.get("Sub Type"),
                        "action": row.get("Action"),
                        "instrument-type": row.get("Instrument Type"),
                        "symbol": row.get("Symbol"),
                        "underlying-symbol": underlying,
                        "executed-at": row.get("Date"),
                        "order-id": row.get("Order #"),
                        "quantity": row.get("Quantity"),
                        "price": _csv_option_price(row),
                        # CSV money columns use thousands separators ("-1,483.00"); store plain numbers.
                        "value": _csv_number(row.get("Value")),
                        "net-value": _csv_number(row.get("Total")),
                        "commission": row.get("Commissions"),
                        "fees": row.get("Fees"),
                    }
                }
            )
    return records


async def fetch_account_history(
    session: Any,
    account: Any,
    start_date: date,
    end_date: date,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    page_offset = 0
    while True:
        remaining = None if limit is None else limit - len(records)
        if remaining is not None and remaining <= 0:
            break
        per_page = PER_PAGE if remaining is None else min(PER_PAGE, remaining)
        transactions = await _unwrap_sdk(
            account.get_history(
                session,
                per_page=per_page,
                page_offset=page_offset,
                sort="Asc",
                start_date=start_date,
                end_date=end_date,
            )
        )
        if not transactions:
            break
        for transaction in transactions:
            records.append(
                {
                    "raw": json_compatible(transaction),
                    "page_offset": page_offset,
                }
            )
            if limit is not None and len(records) >= limit:
                break
        if len(transactions) < per_page or (limit is not None and len(records) >= limit):
            break
        page_offset += 1
    return records
