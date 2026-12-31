from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

from .models import (
    AccountBalanceSnapshot,
    EntryIvrObservation,
    JournalTrade,
    NormalizedHistoryFill,
    RawAccountTransaction,
    TradeEvent,
    TradeMark,
    NORMALIZED_HISTORY_FILL_COLUMNS,
    RAW_ACCOUNT_TRANSACTION_COLUMNS,
    TRADE_COLUMNS,
    TRADE_EVENT_COLUMNS,
)


DEFAULT_DB_PATH = Path("trades.sqlite3")


TRADE_MARK_SCHEMA = """
CREATE TABLE IF NOT EXISTS trade_marks (
    trade_id TEXT NOT NULL,
    mark_date TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    underlying_price REAL,
    mark_value REAL NOT NULL,
    unrealised_pnl REAL NOT NULL,
    pnl_pct_of_max REAL,
    dte_remaining INTEGER NOT NULL,
    ivr REAL,
    source TEXT NOT NULL,
    PRIMARY KEY (trade_id, mark_date)
)
"""

ENTRY_IVR_SCHEMA = """
CREATE TABLE IF NOT EXISTS entry_ivr_observations (
    source_account TEXT NOT NULL,
    symbol TEXT NOT NULL,
    opened_at TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    ivr REAL NOT NULL,
    PRIMARY KEY (source_account, symbol, opened_at)
)
"""

MARKET_CONTEXT_COLUMNS = {"ivr_entry", "underlying_price_entry", "underlying_price_exit"}


SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id TEXT,
    opened_at TEXT,
    closed_at TEXT,
    symbol TEXT,
    strategy_type TEXT,
    expiration TEXT,
    dte_at_entry INTEGER,
    quantity INTEGER,
    strikes TEXT,
    entry_credit REAL,
    entry_debit REAL,
    exit_credit REAL,
    exit_debit REAL,
    net_opening_cashflow REAL,
    net_closing_cashflow REAL,
    max_risk REAL,
    max_profit REAL,
    realised_pnl REAL,
    realised_pnl_source TEXT DEFAULT 'UNKNOWN',
    pnl_pct_of_max REAL,
    winner INTEGER,
    status TEXT,
    opening_side TEXT DEFAULT 'UNKNOWN',
    premium_capture REAL,
    notes TEXT DEFAULT '',
    tags TEXT DEFAULT '',
    source_account TEXT,
    underlying_price_entry REAL,
    underlying_price_exit REAL,
    ivr_entry REAL,
    legs_json TEXT DEFAULT '[]'
)
"""


EVENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS trade_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    event_type TEXT NOT NULL,
    legs_closed TEXT DEFAULT '[]',
    legs_opened TEXT DEFAULT '[]',
    realised_pnl REAL,
    net_cashflow REAL,
    linked_trade_id TEXT,
    notes TEXT DEFAULT ''
)
"""


RAW_ACCOUNT_TRANSACTION_SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_account_transactions (
    raw_id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_account TEXT NOT NULL,
    source_type TEXT NOT NULL,
    external_id TEXT,
    transaction_time TEXT,
    import_start_date TEXT NOT NULL,
    import_end_date TEXT NOT NULL,
    page_offset TEXT,
    fetched_at TEXT NOT NULL,
    raw_json TEXT NOT NULL,
    raw_hash TEXT NOT NULL,
    normalization_status TEXT NOT NULL DEFAULT 'RAW',
    notes TEXT DEFAULT ''
)
"""


NORMALIZED_HISTORY_FILL_SCHEMA = """
CREATE TABLE IF NOT EXISTS normalized_history_fills (
    fill_id INTEGER PRIMARY KEY AUTOINCREMENT,
    raw_id INTEGER NOT NULL,
    source_account TEXT NOT NULL,
    external_id TEXT,
    order_id TEXT,
    global_order_id TEXT,
    leg_count INTEGER,
    executed_at TEXT,
    transaction_date TEXT,
    transaction_type TEXT,
    transaction_sub_type TEXT,
    action TEXT,
    instrument_type TEXT,
    symbol TEXT,
    underlying_symbol TEXT,
    occ_symbol TEXT,
    expiration TEXT,
    strike REAL,
    option_type TEXT,
    quantity REAL,
    price REAL,
    gross_value REAL,
    net_value REAL,
    commission REAL,
    clearing_fees REAL,
    regulatory_fees REAL,
    proprietary_index_option_fees REAL,
    open_close TEXT,
    side TEXT,
    normalization_status TEXT NOT NULL,
    normalization_reason TEXT DEFAULT '',
    created_at TEXT NOT NULL
)
"""


ACCOUNT_BALANCE_SNAPSHOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS account_balance_snapshots (
    source_account TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    net_liquidating_value REAL NOT NULL,
    captured_at TEXT NOT NULL,
    PRIMARY KEY (source_account, snapshot_date)
)
"""


MIGRATIONS: dict[str, str] = {
    "trade_id": "ALTER TABLE trades ADD COLUMN trade_id TEXT",
    "opened_at": "ALTER TABLE trades ADD COLUMN opened_at TEXT",
    "closed_at": "ALTER TABLE trades ADD COLUMN closed_at TEXT",
    "symbol": "ALTER TABLE trades ADD COLUMN symbol TEXT",
    "strategy_type": "ALTER TABLE trades ADD COLUMN strategy_type TEXT",
    "expiration": "ALTER TABLE trades ADD COLUMN expiration TEXT",
    "dte_at_entry": "ALTER TABLE trades ADD COLUMN dte_at_entry INTEGER",
    "quantity": "ALTER TABLE trades ADD COLUMN quantity INTEGER",
    "strikes": "ALTER TABLE trades ADD COLUMN strikes TEXT",
    "entry_credit": "ALTER TABLE trades ADD COLUMN entry_credit REAL",
    "entry_debit": "ALTER TABLE trades ADD COLUMN entry_debit REAL",
    "exit_credit": "ALTER TABLE trades ADD COLUMN exit_credit REAL",
    "exit_debit": "ALTER TABLE trades ADD COLUMN exit_debit REAL",
    "net_opening_cashflow": "ALTER TABLE trades ADD COLUMN net_opening_cashflow REAL",
    "net_closing_cashflow": "ALTER TABLE trades ADD COLUMN net_closing_cashflow REAL",
    "max_risk": "ALTER TABLE trades ADD COLUMN max_risk REAL",
    "max_profit": "ALTER TABLE trades ADD COLUMN max_profit REAL",
    "realised_pnl": "ALTER TABLE trades ADD COLUMN realised_pnl REAL",
    "realised_pnl_source": "ALTER TABLE trades ADD COLUMN realised_pnl_source TEXT DEFAULT 'UNKNOWN'",
    "pnl_pct_of_max": "ALTER TABLE trades ADD COLUMN pnl_pct_of_max REAL",
    "winner": "ALTER TABLE trades ADD COLUMN winner INTEGER",
    "status": "ALTER TABLE trades ADD COLUMN status TEXT",
    "opening_side": "ALTER TABLE trades ADD COLUMN opening_side TEXT DEFAULT 'UNKNOWN'",
    "premium_capture": "ALTER TABLE trades ADD COLUMN premium_capture REAL",
    "notes": "ALTER TABLE trades ADD COLUMN notes TEXT DEFAULT ''",
    "tags": "ALTER TABLE trades ADD COLUMN tags TEXT DEFAULT ''",
    "source_account": "ALTER TABLE trades ADD COLUMN source_account TEXT",
    "underlying_price_entry": "ALTER TABLE trades ADD COLUMN underlying_price_entry REAL",
    "underlying_price_exit": "ALTER TABLE trades ADD COLUMN underlying_price_exit REAL",
    "ivr_entry": "ALTER TABLE trades ADD COLUMN ivr_entry REAL",
    "legs_json": "ALTER TABLE trades ADD COLUMN legs_json TEXT DEFAULT '[]'",
}


EVENT_MIGRATIONS: dict[str, str] = {
    "event_id": "ALTER TABLE trade_events ADD COLUMN event_id INTEGER",
    "trade_id": "ALTER TABLE trade_events ADD COLUMN trade_id TEXT",
    "timestamp": "ALTER TABLE trade_events ADD COLUMN timestamp TEXT",
    "event_type": "ALTER TABLE trade_events ADD COLUMN event_type TEXT",
    "legs_closed": "ALTER TABLE trade_events ADD COLUMN legs_closed TEXT DEFAULT '[]'",
    "legs_opened": "ALTER TABLE trade_events ADD COLUMN legs_opened TEXT DEFAULT '[]'",
    "realised_pnl": "ALTER TABLE trade_events ADD COLUMN realised_pnl REAL",
    "net_cashflow": "ALTER TABLE trade_events ADD COLUMN net_cashflow REAL",
    "linked_trade_id": "ALTER TABLE trade_events ADD COLUMN linked_trade_id TEXT",
    "notes": "ALTER TABLE trade_events ADD COLUMN notes TEXT DEFAULT ''",
}


RAW_ACCOUNT_TRANSACTION_MIGRATIONS: dict[str, str] = {
    "raw_id": "ALTER TABLE raw_account_transactions ADD COLUMN raw_id INTEGER",
    "source_account": "ALTER TABLE raw_account_transactions ADD COLUMN source_account TEXT",
    "source_type": "ALTER TABLE raw_account_transactions ADD COLUMN source_type TEXT",
    "external_id": "ALTER TABLE raw_account_transactions ADD COLUMN external_id TEXT",
    "transaction_time": "ALTER TABLE raw_account_transactions ADD COLUMN transaction_time TEXT",
    "import_start_date": "ALTER TABLE raw_account_transactions ADD COLUMN import_start_date TEXT",
    "import_end_date": "ALTER TABLE raw_account_transactions ADD COLUMN import_end_date TEXT",
    "page_offset": "ALTER TABLE raw_account_transactions ADD COLUMN page_offset TEXT",
    "fetched_at": "ALTER TABLE raw_account_transactions ADD COLUMN fetched_at TEXT",
    "raw_json": "ALTER TABLE raw_account_transactions ADD COLUMN raw_json TEXT",
    "raw_hash": "ALTER TABLE raw_account_transactions ADD COLUMN raw_hash TEXT",
    "normalization_status": "ALTER TABLE raw_account_transactions ADD COLUMN normalization_status TEXT DEFAULT 'RAW'",
    "notes": "ALTER TABLE raw_account_transactions ADD COLUMN notes TEXT DEFAULT ''",
}


NORMALIZED_HISTORY_FILL_MIGRATIONS: dict[str, str] = {
    "fill_id": "ALTER TABLE normalized_history_fills ADD COLUMN fill_id INTEGER",
    "raw_id": "ALTER TABLE normalized_history_fills ADD COLUMN raw_id INTEGER",
    "source_account": "ALTER TABLE normalized_history_fills ADD COLUMN source_account TEXT",
    "external_id": "ALTER TABLE normalized_history_fills ADD COLUMN external_id TEXT",
    "order_id": "ALTER TABLE normalized_history_fills ADD COLUMN order_id TEXT",
    "global_order_id": "ALTER TABLE normalized_history_fills ADD COLUMN global_order_id TEXT",
    "leg_count": "ALTER TABLE normalized_history_fills ADD COLUMN leg_count INTEGER",
    "executed_at": "ALTER TABLE normalized_history_fills ADD COLUMN executed_at TEXT",
    "transaction_date": "ALTER TABLE normalized_history_fills ADD COLUMN transaction_date TEXT",
    "transaction_type": "ALTER TABLE normalized_history_fills ADD COLUMN transaction_type TEXT",
    "transaction_sub_type": "ALTER TABLE normalized_history_fills ADD COLUMN transaction_sub_type TEXT",
    "action": "ALTER TABLE normalized_history_fills ADD COLUMN action TEXT",
    "instrument_type": "ALTER TABLE normalized_history_fills ADD COLUMN instrument_type TEXT",
    "symbol": "ALTER TABLE normalized_history_fills ADD COLUMN symbol TEXT",
    "underlying_symbol": "ALTER TABLE normalized_history_fills ADD COLUMN underlying_symbol TEXT",
    "occ_symbol": "ALTER TABLE normalized_history_fills ADD COLUMN occ_symbol TEXT",
    "expiration": "ALTER TABLE normalized_history_fills ADD COLUMN expiration TEXT",
    "strike": "ALTER TABLE normalized_history_fills ADD COLUMN strike REAL",
    "option_type": "ALTER TABLE normalized_history_fills ADD COLUMN option_type TEXT",
    "quantity": "ALTER TABLE normalized_history_fills ADD COLUMN quantity REAL",
    "price": "ALTER TABLE normalized_history_fills ADD COLUMN price REAL",
    "gross_value": "ALTER TABLE normalized_history_fills ADD COLUMN gross_value REAL",
    "net_value": "ALTER TABLE normalized_history_fills ADD COLUMN net_value REAL",
    "commission": "ALTER TABLE normalized_history_fills ADD COLUMN commission REAL",
    "clearing_fees": "ALTER TABLE normalized_history_fills ADD COLUMN clearing_fees REAL",
    "regulatory_fees": "ALTER TABLE normalized_history_fills ADD COLUMN regulatory_fees REAL",
    "proprietary_index_option_fees": "ALTER TABLE normalized_history_fills ADD COLUMN proprietary_index_option_fees REAL",
    "open_close": "ALTER TABLE normalized_history_fills ADD COLUMN open_close TEXT",
    "side": "ALTER TABLE normalized_history_fills ADD COLUMN side TEXT",
    "normalization_status": "ALTER TABLE normalized_history_fills ADD COLUMN normalization_status TEXT",
    "normalization_reason": "ALTER TABLE normalized_history_fills ADD COLUMN normalization_reason TEXT DEFAULT ''",
    "created_at": "ALTER TABLE normalized_history_fills ADD COLUMN created_at TEXT",
}


def connect(path: Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def table_info(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("PRAGMA table_info(trades)").fetchall()


def legacy_constraints_need_rebuild(rows: list[sqlite3.Row]) -> bool:
    columns = {row["name"]: row for row in rows}
    nullable_now = {"entry_credit", "entry_debit", "max_risk", "max_profit", "realised_pnl", "pnl_pct_of_max"}
    return any(columns.get(column) is not None and int(columns[column]["notnull"] or 0) for column in nullable_now)


def rebuild_trades_table(conn: sqlite3.Connection, rows: list[sqlite3.Row]) -> None:
    existing = {row["name"] for row in rows}
    conn.execute("DROP INDEX IF EXISTS idx_trades_trade_id")
    conn.execute("DROP INDEX IF EXISTS idx_trades_status")
    conn.execute("DROP INDEX IF EXISTS idx_trades_symbol")
    conn.execute("DROP INDEX IF EXISTS idx_trades_strategy")
    conn.execute("ALTER TABLE trades RENAME TO trades_legacy_migration")
    conn.execute(SCHEMA)
    legacy_existing = existing
    expressions: list[str] = []
    for column in TRADE_COLUMNS:
        if column in legacy_existing:
            expressions.append(column)
        elif column == "strategy_type" and "strategy" in legacy_existing:
            expressions.append("strategy")
        elif column in {"notes", "tags"}:
            expressions.append("''")
        elif column in {"opening_side", "realised_pnl_source"}:
            expressions.append("'UNKNOWN'")
        elif column == "legs_json":
            expressions.append("'[]'")
        else:
            expressions.append("NULL")
    conn.execute(
        f"""
        INSERT INTO trades ({", ".join(TRADE_COLUMNS)})
        SELECT {", ".join(expressions)}
        FROM trades_legacy_migration
        """
    )
    conn.execute("DROP TABLE trades_legacy_migration")


def init_db(path: Path = DEFAULT_DB_PATH) -> None:
    with connect(path) as conn:
        conn.execute(SCHEMA)
        conn.execute(EVENT_SCHEMA)
        conn.execute(TRADE_MARK_SCHEMA)
        conn.execute(ENTRY_IVR_SCHEMA)
        conn.execute(RAW_ACCOUNT_TRANSACTION_SCHEMA)
        conn.execute(NORMALIZED_HISTORY_FILL_SCHEMA)
        conn.execute(ACCOUNT_BALANCE_SNAPSHOT_SCHEMA)
        rows = table_info(conn)
        if legacy_constraints_need_rebuild(rows):
            rebuild_trades_table(conn, rows)
            rows = table_info(conn)
        existing = {row["name"] for row in rows}
        for column, statement in MIGRATIONS.items():
            if column not in existing:
                conn.execute(statement)
        event_existing = {row["name"] for row in conn.execute("PRAGMA table_info(trade_events)").fetchall()}
        for column, statement in EVENT_MIGRATIONS.items():
            if column not in event_existing:
                conn.execute(statement)
        raw_existing = {row["name"] for row in conn.execute("PRAGMA table_info(raw_account_transactions)").fetchall()}
        for column, statement in RAW_ACCOUNT_TRANSACTION_MIGRATIONS.items():
            if column not in raw_existing:
                conn.execute(statement)
        normalized_existing = {row["name"] for row in conn.execute("PRAGMA table_info(normalized_history_fills)").fetchall()}
        for column, statement in NORMALIZED_HISTORY_FILL_MIGRATIONS.items():
            if column not in normalized_existing:
                conn.execute(statement)
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_trades_trade_id ON trades(trade_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_status ON trades(status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_symbol ON trades(symbol)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_strategy ON trades(strategy_type)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_trade_events_trade_id ON trade_events(trade_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_trade_events_type ON trade_events(event_type)")
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_raw_account_transactions_account_source_hash
            ON raw_account_transactions(source_account, source_type, raw_hash)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_raw_account_transactions_account_time
            ON raw_account_transactions(source_account, transaction_time)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_raw_account_transactions_status
            ON raw_account_transactions(normalization_status)
            """
        )
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_normalized_history_fills_raw_id
            ON normalized_history_fills(raw_id)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_normalized_history_fills_account_executed_at
            ON normalized_history_fills(source_account, executed_at)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_normalized_history_fills_account_order_id
            ON normalized_history_fills(source_account, order_id)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_normalized_history_fills_underlying_expiration
            ON normalized_history_fills(underlying_symbol, expiration)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_normalized_history_fills_status
            ON normalized_history_fills(normalization_status)
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_account_balance_snapshots_account_captured
            ON account_balance_snapshots(source_account, captured_at DESC)
            """
        )


def row_to_trade(row: sqlite3.Row) -> JournalTrade:
    data = {column: row[column] if column in row.keys() else None for column in TRADE_COLUMNS}
    data["winner"] = None if data["winner"] is None else bool(data["winner"])
    data["quantity"] = int(data["quantity"] or 0)
    data["notes"] = data["notes"] or ""
    data["tags"] = data["tags"] or ""
    data["status"] = data["status"] or "UNKNOWN"
    data["opening_side"] = data["opening_side"] or "UNKNOWN"
    data["realised_pnl_source"] = data["realised_pnl_source"] or "UNKNOWN"
    data["legs_json"] = data["legs_json"] or "[]"
    return JournalTrade(**data)


def row_to_event(row: sqlite3.Row) -> TradeEvent:
    data = {column: row[column] if column in row.keys() else None for column in TRADE_EVENT_COLUMNS}
    data["legs_closed"] = data["legs_closed"] or "[]"
    data["legs_opened"] = data["legs_opened"] or "[]"
    data["notes"] = data["notes"] or ""
    return TradeEvent(**data)


def row_to_raw_account_transaction(row: sqlite3.Row) -> RawAccountTransaction:
    data = {column: row[column] if column in row.keys() else None for column in RAW_ACCOUNT_TRANSACTION_COLUMNS}
    data["normalization_status"] = data["normalization_status"] or "RAW"
    data["notes"] = data["notes"] or ""
    return RawAccountTransaction(**data)


def row_to_normalized_history_fill(row: sqlite3.Row) -> NormalizedHistoryFill:
    data = {column: row[column] if column in row.keys() else None for column in NORMALIZED_HISTORY_FILL_COLUMNS}
    data["raw_id"] = int(data["raw_id"])
    data["normalization_status"] = data["normalization_status"] or "MISSING_REQUIRED_FIELD"
    data["normalization_reason"] = data["normalization_reason"] or ""
    return NormalizedHistoryFill(**data)


def upsert_account_balance_snapshot(
    snapshot: AccountBalanceSnapshot,
    path: Path = DEFAULT_DB_PATH,
) -> None:
    """Keep the freshest verified broker NLV captured for an account/day."""
    init_db(path)
    with connect(path) as conn:
        conn.execute(
            """
            INSERT INTO account_balance_snapshots
                (source_account, snapshot_date, net_liquidating_value, captured_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(source_account, snapshot_date) DO UPDATE SET
                net_liquidating_value = excluded.net_liquidating_value,
                captured_at = excluded.captured_at
            WHERE excluded.captured_at >= account_balance_snapshots.captured_at
            """,
            (
                snapshot.source_account,
                snapshot.snapshot_date,
                snapshot.net_liquidating_value,
                snapshot.captured_at,
            ),
        )


def latest_account_balance_snapshot(
    source_account: str,
    path: Path = DEFAULT_DB_PATH,
) -> AccountBalanceSnapshot | None:
    init_db(path)
    with connect(path) as conn:
        row = conn.execute(
            """
            SELECT source_account, snapshot_date, net_liquidating_value, captured_at
            FROM account_balance_snapshots
            WHERE source_account = ?
            ORDER BY captured_at DESC, snapshot_date DESC
            LIMIT 1
            """,
            (source_account,),
        ).fetchone()
    return AccountBalanceSnapshot(**dict(row)) if row else None


def canonical_raw_json(raw_payload: Any) -> str:
    return json.dumps(raw_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def raw_transaction_hash(raw_payload: Any) -> str:
    return hashlib.sha256(canonical_raw_json(raw_payload).encode("utf-8")).hexdigest()


def upsert_raw_account_transaction(
    *,
    source_account: str,
    source_type: str,
    raw_payload: dict[str, Any],
    import_start_date: str,
    import_end_date: str,
    fetched_at: str,
    external_id: str | None = None,
    transaction_time: str | None = None,
    page_offset: str | None = None,
    normalization_status: str = "RAW",
    notes: str = "",
    path: Path = DEFAULT_DB_PATH,
) -> Literal["inserted", "skipped"]:
    init_db(path)
    raw_json = canonical_raw_json(raw_payload)
    raw_hash = raw_transaction_hash(raw_payload)
    columns = [column for column in RAW_ACCOUNT_TRANSACTION_COLUMNS if column != "raw_id"]
    values = [
        source_account,
        source_type,
        external_id,
        transaction_time,
        import_start_date,
        import_end_date,
        page_offset,
        fetched_at,
        raw_json,
        raw_hash,
        normalization_status,
        notes,
    ]
    with connect(path) as conn:
        cur = conn.execute(
            f"""
            INSERT OR IGNORE INTO raw_account_transactions ({", ".join(columns)})
            VALUES ({", ".join("?" for _ in columns)})
            """,
            values,
        )
        return "inserted" if cur.rowcount else "skipped"


def known_raw_transaction_hashes(source_account: str, path: Path = DEFAULT_DB_PATH) -> set[str]:
    init_db(path)
    with connect(path) as conn:
        return {row[0] for row in conn.execute(
            "SELECT raw_hash FROM raw_account_transactions WHERE source_account = ?", (source_account,),
        )}


def unnormalized_raw_transactions(source_account: str, path: Path = DEFAULT_DB_PATH) -> list[RawAccountTransaction]:
    init_db(path)
    with connect(path) as conn:
        return [row_to_raw_account_transaction(row) for row in conn.execute(
            """SELECT * FROM raw_account_transactions r
               WHERE source_account = ? AND normalization_status = 'RAW'
                 AND NOT EXISTS (SELECT 1 FROM normalized_history_fills f WHERE f.raw_id = r.raw_id)
               ORDER BY raw_id""", (source_account,),
        )]


def list_raw_account_transactions(
    filters: dict[str, Any] | None = None,
    path: Path = DEFAULT_DB_PATH,
) -> list[RawAccountTransaction]:
    init_db(path)
    filters = filters or {}
    where: list[str] = []
    params: list[Any] = []
    if account := filters.get("account"):
        where.append("source_account = ?")
        params.append(str(account))
    if source_type := filters.get("source_type"):
        where.append("source_type = ?")
        params.append(str(source_type))
    if status := filters.get("status"):
        where.append("normalization_status = ?")
        params.append(str(status))
    limit_value = filters["limit"] if "limit" in filters else 20
    limit = None if limit_value is None else int(limit_value)
    limit_clause = "" if limit is None else "LIMIT ?"
    query_params = params if limit is None else params + [limit]
    where_clause = f"WHERE {' AND '.join(where)}" if where else ""
    with connect(path) as conn:
        rows = conn.execute(
            f"""
            SELECT {", ".join(RAW_ACCOUNT_TRANSACTION_COLUMNS)}
            FROM raw_account_transactions
            {where_clause}
            ORDER BY COALESCE(transaction_time, fetched_at) DESC, raw_id DESC
            {limit_clause}
            """,
            query_params,
        ).fetchall()
    return [row_to_raw_account_transaction(row) for row in rows]


def upsert_normalized_history_fill(
    fill: NormalizedHistoryFill,
    path: Path = DEFAULT_DB_PATH,
) -> Literal["inserted", "skipped"]:
    init_db(path)
    data = asdict(fill)
    columns = [column for column in NORMALIZED_HISTORY_FILL_COLUMNS if column != "fill_id"]
    values = [data[column] for column in columns]
    with connect(path) as conn:
        cur = conn.execute(
            f"""
            INSERT OR IGNORE INTO normalized_history_fills ({", ".join(columns)})
            VALUES ({", ".join("?" for _ in columns)})
            """,
            values,
        )
        return "inserted" if cur.rowcount else "skipped"


def list_normalized_history_fills(
    filters: dict[str, Any] | None = None,
    path: Path = DEFAULT_DB_PATH,
) -> list[NormalizedHistoryFill]:
    init_db(path)
    filters = filters or {}
    where: list[str] = []
    params: list[Any] = []
    if account := filters.get("account"):
        where.append("source_account = ?")
        params.append(str(account))
    if status := filters.get("status"):
        where.append("normalization_status = ?")
        params.append(str(status))
    limit_value = filters["limit"] if "limit" in filters else 50
    limit = None if limit_value is None else int(limit_value)
    limit_clause = "" if limit is None else "LIMIT ?"
    query_params = params if limit is None else params + [limit]
    where_clause = f"WHERE {' AND '.join(where)}" if where else ""
    with connect(path) as conn:
        rows = conn.execute(
            f"""
            SELECT {", ".join(NORMALIZED_HISTORY_FILL_COLUMNS)}
            FROM normalized_history_fills
            {where_clause}
            ORDER BY COALESCE(executed_at, transaction_date, created_at) DESC, fill_id DESC
            {limit_clause}
            """,
            query_params,
        ).fetchall()
    return [row_to_normalized_history_fill(row) for row in rows]


def upsert_trade(trade: JournalTrade, path: Path = DEFAULT_DB_PATH) -> bool:
    init_db(path)
    data = asdict(trade)
    data["winner"] = None if trade.winner is None else int(trade.winner)
    with connect(path) as conn:
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(trades)").fetchall()}
        insert_columns = list(TRADE_COLUMNS)
        legacy_values: dict[str, Any] = {}
        if "strategy" in existing and "strategy" not in insert_columns:
            insert_columns.append("strategy")
            legacy_values["strategy"] = trade.strategy_type
        values = [data[column] if column in data else legacy_values[column] for column in insert_columns]
        placeholders = ", ".join("?" for _ in insert_columns)
        updates = ", ".join(
            f"{column}=COALESCE(trades.{column}, excluded.{column})"
            if column in MARKET_CONTEXT_COLUMNS else f"{column}=excluded.{column}"
            for column in TRADE_COLUMNS if column != "trade_id"
        )
        before = conn.total_changes
        conn.execute(
            f"""
            INSERT INTO trades ({", ".join(insert_columns)})
            VALUES ({placeholders})
            ON CONFLICT(trade_id) DO UPDATE SET {updates}
            """,
            values,
        )
        return conn.total_changes > before


def upsert_trade_mark(mark: TradeMark, path: Path = DEFAULT_DB_PATH) -> None:
    data = asdict(mark)
    columns = ", ".join(data)
    values = ", ".join(f":{column}" for column in data)
    updates = ", ".join(
        f"{column}=excluded.{column}" for column in data if column not in {"trade_id", "mark_date"}
    )
    with closing(connect(path)) as conn, conn:
        conn.execute(
            f"""
            INSERT INTO trade_marks ({columns})
            SELECT {values} WHERE EXISTS (
                SELECT 1 FROM trades WHERE trade_id = :trade_id AND status IN ('OPEN', 'ADJUSTED', 'REVIEW')
            )
            ON CONFLICT(trade_id, mark_date) DO UPDATE SET {updates}
            WHERE excluded.captured_at >= trade_marks.captured_at
            """,
            data,
        )


def record_entry_ivr(observation: EntryIvrObservation, path: Path = DEFAULT_DB_PATH) -> None:
    """Keep the first reading for a position; it is the closest to the open."""
    data = asdict(observation)
    with closing(connect(path)) as conn, conn:
        conn.execute(ENTRY_IVR_SCHEMA)
        conn.execute(
            f"""
            INSERT INTO entry_ivr_observations ({", ".join(data)})
            VALUES ({", ".join(f":{column}" for column in data)})
            ON CONFLICT(source_account, symbol, opened_at) DO NOTHING
            """,
            data,
        )


def list_entry_ivrs(source_account: str, path: Path = DEFAULT_DB_PATH) -> list[EntryIvrObservation]:
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'entry_ivr_observations'"
        ).fetchone():
            return []
        return [
            EntryIvrObservation(**dict(row))
            for row in conn.execute(
                "SELECT * FROM entry_ivr_observations WHERE source_account = ? ORDER BY opened_at", (source_account,)
            )
        ]


def read_trade_marks(conn: sqlite3.Connection, trade_id: str) -> list[TradeMark]:
    return [
        TradeMark(**dict(row))
        for row in conn.execute("SELECT * FROM trade_marks WHERE trade_id = ? ORDER BY mark_date", (trade_id,))
    ]


def list_trade_marks(trade_id: str, path: Path = DEFAULT_DB_PATH) -> list[TradeMark]:
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'trade_marks'").fetchone():
            return []
        return read_trade_marks(conn, trade_id)


def trade_mark_excursion(marks: list[TradeMark]) -> dict[str, float | int | None]:
    pnls = [mark.unrealised_pnl for mark in marks]
    return {"mae": min(pnls, default=None), "mfe": max(pnls, default=None), "mark_count": len(pnls)}


def insert_trade_if_absent(trade: JournalTrade, path: Path = DEFAULT_DB_PATH) -> bool:
    init_db(path)
    data = asdict(trade)
    data["winner"] = None if trade.winner is None else int(trade.winner)
    with connect(path) as conn:
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(trades)").fetchall()}
        insert_columns = list(TRADE_COLUMNS)
        legacy_values: dict[str, Any] = {}
        if "strategy" in existing and "strategy" not in insert_columns:
            insert_columns.append("strategy")
            legacy_values["strategy"] = trade.strategy_type
        values = [data[column] if column in data else legacy_values[column] for column in insert_columns]
        cur = conn.execute(
            f"""
            INSERT OR IGNORE INTO trades ({", ".join(insert_columns)})
            VALUES ({", ".join("?" for _ in insert_columns)})
            """,
            values,
        )
        return cur.rowcount == 1


def list_trades(filters: dict[str, Any] | None = None, path: Path = DEFAULT_DB_PATH) -> list[JournalTrade]:
    init_db(path)
    filters = filters or {}
    where: list[str] = ["trade_id IS NOT NULL"]
    params: list[Any] = []
    if status := filters.get("status"):
        where.append("status = ?")
        params.append(status)
    if symbol := filters.get("symbol"):
        where.append("symbol = ?")
        params.append(str(symbol).upper())
    if strategy := filters.get("strategy"):
        where.append("strategy_type = ?")
        params.append(strategy)
    if days := filters.get("days"):
        where.append("date(opened_at) >= date('now', ?)")
        params.append(f"-{int(days)} days")
    if filters.get("only_winners"):
        where.append("winner = 1")
    if filters.get("only_losers"):
        where.append("winner = 0")
    limit = int(filters.get("limit") or 20)
    with connect(path) as conn:
        rows = conn.execute(
            f"""
            SELECT {", ".join(TRADE_COLUMNS)}
            FROM trades
            WHERE {" AND ".join(where)}
            ORDER BY COALESCE(closed_at, opened_at) DESC
            LIMIT ?
            """,
            params + [limit],
        ).fetchall()
    return [row_to_trade(row) for row in rows]


def open_trade_ids(source_account: str | None, path: Path = DEFAULT_DB_PATH) -> set[str]:
    init_db(path)
    where = "status IN ('OPEN', 'ADJUSTED', 'REVIEW') AND trade_id IS NOT NULL"
    params: list[Any] = []
    if source_account:
        where += " AND source_account = ?"
        params.append(source_account)
    with connect(path) as conn:
        return {str(row["trade_id"]) for row in conn.execute(f"SELECT trade_id FROM trades WHERE {where}", params)}


def open_trades(source_account: str | None, path: Path = DEFAULT_DB_PATH) -> list[JournalTrade]:
    init_db(path)
    where = "status IN ('OPEN', 'ADJUSTED', 'REVIEW') AND trade_id IS NOT NULL"
    params: list[Any] = []
    if source_account:
        where += " AND source_account = ?"
        params.append(source_account)
    with connect(path) as conn:
        rows = conn.execute(
            f"""
            SELECT {", ".join(TRADE_COLUMNS)}
            FROM trades
            WHERE {where}
            """,
            params,
        ).fetchall()
    return [row_to_trade(row) for row in rows]


def get_trade(trade_id: str, path: Path = DEFAULT_DB_PATH) -> JournalTrade | None:
    init_db(path)
    with connect(path) as conn:
        row = conn.execute(
            f"""
            SELECT {", ".join(TRADE_COLUMNS)}
            FROM trades
            WHERE trade_id = ?
            """,
            [trade_id],
        ).fetchone()
    return row_to_trade(row) if row else None


def add_trade_event(event: TradeEvent, path: Path = DEFAULT_DB_PATH) -> int:
    init_db(path)
    data = asdict(event)
    columns = [column for column in TRADE_EVENT_COLUMNS if column != "event_id"]
    values = [data[column] for column in columns]
    with connect(path) as conn:
        cur = conn.execute(
            f"""
            INSERT INTO trade_events ({", ".join(columns)})
            VALUES ({", ".join("?" for _ in columns)})
            """,
            values,
        )
        return int(cur.lastrowid)


def list_trade_events(trade_id: str | None = None, path: Path = DEFAULT_DB_PATH) -> list[TradeEvent]:
    init_db(path)
    where = ""
    params: list[Any] = []
    if trade_id:
        where = "WHERE trade_id = ?"
        params.append(trade_id)
    with connect(path) as conn:
        rows = conn.execute(
            f"""
            SELECT {", ".join(TRADE_EVENT_COLUMNS)}
            FROM trade_events
            {where}
            ORDER BY timestamp, event_id
            """,
            params,
        ).fetchall()
    return [row_to_event(row) for row in rows]


def get_trade_event(event_id: int, path: Path = DEFAULT_DB_PATH) -> TradeEvent | None:
    init_db(path)
    with connect(path) as conn:
        row = conn.execute(
            f"SELECT {', '.join(TRADE_EVENT_COLUMNS)} FROM trade_events WHERE event_id = ?",
            [event_id],
        ).fetchone()
    return row_to_event(row) if row else None


def update_trade_event_pnl(event_id: int, realised_pnl: float, path: Path = DEFAULT_DB_PATH) -> TradeEvent | None:
    init_db(path)
    with connect(path) as conn:
        conn.execute(
            """
            UPDATE trade_events
            SET realised_pnl = ?, notes = trim(coalesce(notes, '') || CASE WHEN coalesce(notes, '') = '' THEN '' ELSE '; ' END || 'realised P/L manually repaired')
            WHERE event_id = ?
            """,
            [round(realised_pnl, 2), event_id],
        )
    return get_trade_event(event_id, path)


def mark_missing_closed(active_ids: set[str], source_account: str | None, closed_at: str, path: Path = DEFAULT_DB_PATH) -> int:
    init_db(path)
    current_open = open_trade_ids(source_account, path)
    missing = sorted(current_open - active_ids)
    if not missing:
        return 0
    placeholders = ", ".join("?" for _ in missing)
    params: list[Any] = [closed_at, "CLOSED"] + missing
    account_clause = ""
    if source_account:
        account_clause = " AND source_account = ?"
        params.append(source_account)
    with connect(path) as conn:
        cur = conn.execute(
            f"""
            UPDATE trades
            SET closed_at = COALESCE(closed_at, ?), status = ?
            WHERE trade_id IN ({placeholders}){account_clause}
            """,
            params,
        )
        return cur.rowcount
