from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class JournalTrade:
    trade_id: str
    opened_at: str
    closed_at: str | None
    symbol: str
    strategy_type: str
    expiration: str
    dte_at_entry: int | None
    quantity: int
    strikes: str
    entry_credit: float | None
    exit_debit: float | None
    max_risk: float | None
    realised_pnl: float | None
    pnl_pct_of_max: float | None
    winner: bool | None
    status: str
    notes: str = ""
    tags: str = ""
    source_account: str | None = None
    underlying_price_entry: float | None = None
    underlying_price_exit: float | None = None
    ivr_entry: float | None = None
    entry_debit: float | None = None
    exit_credit: float | None = None
    net_opening_cashflow: float | None = None
    net_closing_cashflow: float | None = None
    realised_pnl_source: str = "UNKNOWN"
    legs_json: str = "[]"
    opening_side: str = "UNKNOWN"
    max_profit: float | None = None
    premium_capture: float | None = None


@dataclass(frozen=True)
class TradeMark:
    trade_id: str
    mark_date: str
    captured_at: str
    underlying_price: float | None
    mark_value: float
    unrealised_pnl: float
    pnl_pct_of_max: float | None
    dte_remaining: int
    ivr: float | None
    source: str


@dataclass(frozen=True)
class EntryIvrObservation:
    """Broker IV rank read soon after a position was opened."""

    source_account: str
    symbol: str
    opened_at: str
    observed_at: str
    ivr: float


@dataclass(frozen=True)
class TradeEvent:
    event_id: int | None
    trade_id: str
    timestamp: str
    event_type: str
    legs_closed: str = "[]"
    legs_opened: str = "[]"
    realised_pnl: float | None = None
    net_cashflow: float | None = None
    linked_trade_id: str | None = None
    notes: str = ""


@dataclass(frozen=True)
class RawAccountTransaction:
    raw_id: int | None
    source_account: str
    source_type: str
    external_id: str | None
    transaction_time: str | None
    import_start_date: str
    import_end_date: str
    page_offset: str | None
    fetched_at: str
    raw_json: str
    raw_hash: str
    normalization_status: str = "RAW"
    notes: str = ""


@dataclass(frozen=True)
class NormalizedHistoryFill:
    fill_id: int | None
    raw_id: int
    source_account: str
    external_id: str | None = None
    order_id: str | None = None
    global_order_id: str | None = None
    leg_count: int | None = None
    executed_at: str | None = None
    transaction_date: str | None = None
    transaction_type: str | None = None
    transaction_sub_type: str | None = None
    action: str | None = None
    instrument_type: str | None = None
    symbol: str | None = None
    underlying_symbol: str | None = None
    occ_symbol: str | None = None
    expiration: str | None = None
    strike: float | None = None
    option_type: str | None = None
    quantity: float | None = None
    price: float | None = None
    gross_value: float | None = None
    net_value: float | None = None
    commission: float | None = None
    clearing_fees: float | None = None
    regulatory_fees: float | None = None
    proprietary_index_option_fees: float | None = None
    open_close: str | None = None
    side: str | None = None
    normalization_status: str = "MISSING_REQUIRED_FIELD"
    normalization_reason: str = ""
    created_at: str = ""


@dataclass(frozen=True)
class AccountBalanceSnapshot:
    source_account: str
    snapshot_date: str
    net_liquidating_value: float
    captured_at: str


TRADE_COLUMNS = [
    "trade_id",
    "opened_at",
    "closed_at",
    "symbol",
    "strategy_type",
    "expiration",
    "dte_at_entry",
    "quantity",
    "strikes",
    "entry_credit",
    "entry_debit",
    "exit_credit",
    "exit_debit",
    "net_opening_cashflow",
    "net_closing_cashflow",
    "max_risk",
    "max_profit",
    "realised_pnl",
    "realised_pnl_source",
    "pnl_pct_of_max",
    "winner",
    "status",
    "opening_side",
    "premium_capture",
    "notes",
    "tags",
    "source_account",
    "underlying_price_entry",
    "underlying_price_exit",
    "ivr_entry",
    "legs_json",
]


TRADE_EVENT_COLUMNS = [
    "event_id",
    "trade_id",
    "timestamp",
    "event_type",
    "legs_closed",
    "legs_opened",
    "realised_pnl",
    "net_cashflow",
    "linked_trade_id",
    "notes",
]


RAW_ACCOUNT_TRANSACTION_COLUMNS = [
    "raw_id",
    "source_account",
    "source_type",
    "external_id",
    "transaction_time",
    "import_start_date",
    "import_end_date",
    "page_offset",
    "fetched_at",
    "raw_json",
    "raw_hash",
    "normalization_status",
    "notes",
]


NORMALIZED_HISTORY_FILL_COLUMNS = [
    "fill_id",
    "raw_id",
    "source_account",
    "external_id",
    "order_id",
    "global_order_id",
    "leg_count",
    "executed_at",
    "transaction_date",
    "transaction_type",
    "transaction_sub_type",
    "action",
    "instrument_type",
    "symbol",
    "underlying_symbol",
    "occ_symbol",
    "expiration",
    "strike",
    "option_type",
    "quantity",
    "price",
    "gross_value",
    "net_value",
    "commission",
    "clearing_fees",
    "regulatory_fees",
    "proprietary_index_option_fees",
    "open_close",
    "side",
    "normalization_status",
    "normalization_reason",
    "created_at",
]
