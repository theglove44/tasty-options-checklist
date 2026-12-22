from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from journal.models import NormalizedHistoryFill, RawAccountTransaction


NORMALIZED = "NORMALIZED"
UNSUPPORTED_INSTRUMENT = "UNSUPPORTED_INSTRUMENT"
NON_TRADE = "NON_TRADE"
UNPARSEABLE_SYMBOL = "UNPARSEABLE_SYMBOL"
MISSING_REQUIRED_FIELD = "MISSING_REQUIRED_FIELD"


STANDARD_OPTION_INSTRUMENT_TYPES = {
    "equity option",
    "index option",
    "option",
}


SETTLEMENT = "SETTLEMENT"
SETTLEMENT_SUB_TYPES = {
    "expiration", "exercise", "assignment", "cash settled exercise", "cash settled assignment",
}


STANDARD_OPTION_RE = re.compile(r"^\s*([A-Z][A-Z0-9.]{0,5})\s+(\d{6})([CP])(\d{8})\s*$")


def raw_value(payload: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = payload.get(key)
        if value is not None:
            return value
    return None


def text_value(payload: dict[str, Any], *keys: str) -> str | None:
    value = raw_value(payload, *keys)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalized_label(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = text.replace("_", " ").replace("-", " ")
    return re.sub(r"\s+", " ", text)


def parse_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    text = str(value).strip().replace(",", "").replace("$", "")
    if text == "":
        return None
    if text.startswith("(") and text.endswith(")"):
        text = f"-{text[1:-1]}"
    try:
        return float(Decimal(text))
    except (InvalidOperation, ValueError):
        return None


def parse_int(value: Any) -> int | None:
    parsed = parse_number(value)
    if parsed is None:
        return None
    return int(parsed)


def parse_standard_option_symbol(symbol: str) -> dict[str, Any] | None:
    match = STANDARD_OPTION_RE.match(symbol)
    if not match:
        return None
    yy = int(match.group(2)[:2])
    mm = int(match.group(2)[2:4])
    dd = int(match.group(2)[4:6])
    try:
        expiration = date(2000 + yy, mm, dd).isoformat()
    except ValueError:
        return None
    return {
        "underlying": match.group(1).upper(),
        "expiration": expiration,
        "option_type": "call" if match.group(3) == "C" else "put",
        "strike": int(match.group(4)) / 1000,
    }


def future_option_like(instrument_type: str | None, symbol: str | None, underlying_symbol: str | None) -> bool:
    instrument = normalized_label(instrument_type)
    symbol_text = (symbol or "").strip()
    underlying = (underlying_symbol or "").strip()
    return (
        "future option" in instrument
        or instrument == "future"
        or symbol_text.startswith("./")
        or symbol_text.startswith("/")
        or underlying.startswith("/")
    )


def parse_open_close_side(*values: str | None) -> tuple[str, str, str] | None:
    mapping = {
        "buy to open": ("Buy to Open", "BUY", "OPEN"),
        "bto": ("Buy to Open", "BUY", "OPEN"),
        "sell to open": ("Sell to Open", "SELL", "OPEN"),
        "sto": ("Sell to Open", "SELL", "OPEN"),
        "buy to close": ("Buy to Close", "BUY", "CLOSE"),
        "btc": ("Buy to Close", "BUY", "CLOSE"),
        "sell to close": ("Sell to Close", "SELL", "CLOSE"),
        "stc": ("Sell to Close", "SELL", "CLOSE"),
    }
    for value in values:
        parsed = mapping.get(normalized_label(value))
        if parsed:
            return parsed
    return None


def settlement_fill(fill: NormalizedHistoryFill, raw_json: str) -> NormalizedHistoryFill | None:
    """Add the contract and quantity that normalization leaves out of option settlement rows."""
    parsed = parse_standard_option_symbol(fill.symbol or "")
    if normalized_label(fill.transaction_sub_type) not in SETTLEMENT_SUB_TYPES or parsed is None:
        return None
    try:
        quantity = parse_number(json.loads(raw_json).get("quantity"))
    except (AttributeError, TypeError, ValueError):
        return None
    return replace(
        fill, quantity=quantity, occ_symbol=fill.symbol, expiration=parsed["expiration"], strike=parsed["strike"],
        option_type=parsed["option_type"], underlying_symbol=fill.underlying_symbol or parsed["underlying"],
        open_close=SETTLEMENT,
    )


def empty_candidate(raw: RawAccountTransaction, created_at: str) -> NormalizedHistoryFill:
    return NormalizedHistoryFill(
        fill_id=None,
        raw_id=int(raw.raw_id or 0),
        source_account=raw.source_account,
        external_id=raw.external_id,
        normalization_status=MISSING_REQUIRED_FIELD,
        normalization_reason="normalization did not run",
        created_at=created_at,
    )


def candidate_with_status(
    candidate: NormalizedHistoryFill,
    status: str,
    reason: str,
    **updates: Any,
) -> NormalizedHistoryFill:
    return replace(candidate, normalization_status=status, normalization_reason=reason, **updates)


def normalize_raw_account_transaction(
    raw: RawAccountTransaction,
    created_at: str | None = None,
) -> NormalizedHistoryFill:
    created = created_at or datetime.now(timezone.utc).isoformat(timespec="seconds")
    candidate = empty_candidate(raw, created)
    try:
        payload = json.loads(raw.raw_json)
    except json.JSONDecodeError:
        return candidate_with_status(candidate, MISSING_REQUIRED_FIELD, "raw_json is not valid JSON")
    if not isinstance(payload, dict):
        return candidate_with_status(candidate, MISSING_REQUIRED_FIELD, "raw_json is not an object")

    transaction_type = text_value(payload, "transaction-type", "transaction_type")
    transaction_sub_type = text_value(payload, "transaction-sub-type", "transaction_sub_type")
    raw_action = text_value(payload, "action")
    instrument_type = text_value(payload, "instrument-type", "instrument_type")
    symbol = text_value(payload, "symbol", "instrument-symbol", "instrument_symbol")
    underlying_symbol = text_value(payload, "underlying-symbol", "underlying_symbol", "underlying")
    executed_at = text_value(payload, "executed-at", "executed_at")
    transaction_date = text_value(payload, "transaction-date", "transaction_date")
    order_id = text_value(payload, "order-id", "order_id")
    global_order_id = text_value(payload, "ext-global-order-number", "ext_global_order_number")

    candidate = replace(
        candidate,
        order_id=order_id,
        global_order_id=global_order_id,
        leg_count=parse_int(raw_value(payload, "leg-count", "leg_count")),
        executed_at=executed_at,
        transaction_date=transaction_date,
        transaction_type=transaction_type,
        transaction_sub_type=transaction_sub_type,
        action=raw_action or transaction_sub_type,
        instrument_type=instrument_type,
        symbol=symbol,
        underlying_symbol=underlying_symbol,
        gross_value=parse_number(raw_value(payload, "value", "gross-value", "gross_value")),
        net_value=parse_number(raw_value(payload, "net-value", "net_value")),
        commission=parse_number(raw_value(payload, "commission", "commissions", "commission-value", "commission_value")),
        clearing_fees=parse_number(raw_value(payload, "clearing-fees", "clearing_fees")),
        regulatory_fees=parse_number(raw_value(payload, "regulatory-fees", "regulatory_fees")),
        proprietary_index_option_fees=parse_number(
            raw_value(payload, "proprietary-index-option-fees", "proprietary_index_option_fees")
        ),
    )

    if transaction_type is None:
        return candidate_with_status(candidate, MISSING_REQUIRED_FIELD, "missing transaction-type")
    if normalized_label(transaction_type) != "trade":
        return candidate_with_status(candidate, NON_TRADE, f"transaction-type is {transaction_type!r}")

    if future_option_like(instrument_type, symbol, underlying_symbol):
        return candidate_with_status(candidate, UNSUPPORTED_INSTRUMENT, "future options are not supported in Stage 3")
    if instrument_type is None:
        return candidate_with_status(candidate, MISSING_REQUIRED_FIELD, "missing instrument-type")
    if normalized_label(instrument_type) not in STANDARD_OPTION_INSTRUMENT_TYPES:
        return candidate_with_status(candidate, UNSUPPORTED_INSTRUMENT, f"instrument-type is {instrument_type!r}")
    if symbol is None:
        return candidate_with_status(candidate, MISSING_REQUIRED_FIELD, "missing symbol")

    parsed_symbol = parse_standard_option_symbol(symbol)
    if parsed_symbol is None:
        return candidate_with_status(candidate, UNPARSEABLE_SYMBOL, "symbol is not a supported standard option format")

    action = parse_open_close_side(transaction_sub_type, raw_action)
    if action is None:
        return candidate_with_status(candidate, MISSING_REQUIRED_FIELD, "missing supported open/close action")
    canonical_action, side, open_close = action

    quantity = parse_number(raw_value(payload, "quantity"))
    price = parse_number(raw_value(payload, "price"))
    missing = []
    if quantity is None:
        missing.append("quantity")
    if price is None:
        missing.append("price")
    if not (executed_at or transaction_date):
        missing.append("executed-at or transaction-date")
    if missing:
        return candidate_with_status(candidate, MISSING_REQUIRED_FIELD, f"missing {', '.join(missing)}")

    return candidate_with_status(
        candidate,
        NORMALIZED,
        "",
        action=canonical_action,
        underlying_symbol=underlying_symbol or parsed_symbol["underlying"],
        occ_symbol=symbol,
        expiration=parsed_symbol["expiration"],
        strike=parsed_symbol["strike"],
        option_type=parsed_symbol["option_type"],
        quantity=quantity,
        price=price,
        open_close=open_close,
        side=side,
    )
