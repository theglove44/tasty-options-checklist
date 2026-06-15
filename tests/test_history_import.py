import json
from datetime import date

from journal import db as journal_db
from tasty.history_normalization import (
    MISSING_REQUIRED_FIELD,
    NON_TRADE,
    NORMALIZED,
    UNPARSEABLE_SYMBOL,
    UNSUPPORTED_INSTRUMENT,
    normalize_raw_account_transaction,
)
import tasty_checklist as checklist_module
from tasty_checklist import build_parser


def valid_standard_option_payload(**overrides):
    payload = {
        "id": "txn-1",
        "transaction-type": "Trade",
        "transaction-sub-type": "Buy to Open",
        "action": "Buy to Open",
        "instrument-type": "Equity Option",
        "symbol": "SPY 250321C00500000",
        "underlying-symbol": "SPY",
        "executed-at": "2025-03-03T15:31:00+00:00",
        "transaction-date": "2025-03-03",
        "order-id": "100",
        "ext-global-order-number": "G100",
        "leg-count": "1",
        "quantity": "2",
        "price": "1.23",
        "value": "246.00",
        "net-value": "244.70",
        "commission": "1.00",
        "clearing-fees": "0.10",
        "regulatory-fees": "0.02",
        "proprietary-index-option-fees": "0.00",
    }
    payload.update(overrides)
    return payload


def store_raw_transaction(tmp_path, payload, source_account="acct-1"):
    journal_db.upsert_raw_account_transaction(
        source_account=source_account,
        source_type="account_history",
        external_id=str(payload.get("id", "txn")),
        transaction_time=payload.get("executed-at") or payload.get("transaction-date"),
        import_start_date="2025-01-01",
        import_end_date="2025-12-31",
        page_offset="0",
        fetched_at="2026-06-12T12:00:00+00:00",
        raw_payload=payload,
        path=tmp_path,
    )
    return journal_db.list_raw_account_transactions({"account": source_account, "limit": 1}, tmp_path)[0]


def store_standard_raw_transactions(db_path, count):
    for index in range(count):
        payload = valid_standard_option_payload(
            id=f"txn-{index}",
            **{
                "order-id": f"order-{index}",
                "executed-at": f"2025-03-03T15:{index % 60:02d}:{index // 60:02d}+00:00",
            },
        )
        journal_db.upsert_raw_account_transaction(
            source_account="acct-1",
            source_type="account_history",
            external_id=str(payload["id"]),
            transaction_time=payload["executed-at"],
            import_start_date="2025-01-01",
            import_end_date="2025-12-31",
            page_offset="0",
            fetched_at="2026-06-12T12:00:00+00:00",
            raw_payload=payload,
            path=db_path,
        )


def test_init_db_creates_raw_account_transactions_table_and_indexes(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    journal_db.init_db(db_path)

    with journal_db.connect(db_path) as conn:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'raw_account_transactions'"
        ).fetchone()
        indexes = {row["name"] for row in conn.execute("PRAGMA index_list(raw_account_transactions)").fetchall()}

    assert table is not None
    assert "idx_raw_account_transactions_account_source_hash" in indexes
    assert "idx_raw_account_transactions_account_time" in indexes
    assert "idx_raw_account_transactions_status" in indexes


def test_init_db_creates_normalized_history_fills_table_and_indexes(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    journal_db.init_db(db_path)

    with journal_db.connect(db_path) as conn:
        table = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'normalized_history_fills'"
        ).fetchone()
        indexes = {row["name"] for row in conn.execute("PRAGMA index_list(normalized_history_fills)").fetchall()}

    assert table is not None
    assert "idx_normalized_history_fills_raw_id" in indexes
    assert "idx_normalized_history_fills_account_executed_at" in indexes
    assert "idx_normalized_history_fills_account_order_id" in indexes
    assert "idx_normalized_history_fills_underlying_expiration" in indexes
    assert "idx_normalized_history_fills_status" in indexes


def test_raw_transaction_hash_is_stable_for_key_order():
    left = {"id": 1, "nested": {"b": 2, "a": 1}, "items": [{"z": 9, "a": 0}]}
    right = {"items": [{"a": 0, "z": 9}], "nested": {"a": 1, "b": 2}, "id": 1}

    assert journal_db.raw_transaction_hash(left) == journal_db.raw_transaction_hash(right)


def test_upsert_raw_account_transaction_is_idempotent_and_preserves_json(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    payload = {"id": 123, "executed-at": "2025-01-03T14:30:00+00:00", "nested": {"b": 2, "a": 1}}

    first = journal_db.upsert_raw_account_transaction(
        source_account="acct-1",
        source_type="account_history",
        external_id="123",
        transaction_time="2025-01-03T14:30:00+00:00",
        import_start_date="2025-01-01",
        import_end_date="2025-01-31",
        page_offset="0",
        fetched_at="2026-06-10T12:00:00+00:00",
        raw_payload=payload,
        path=db_path,
    )
    second = journal_db.upsert_raw_account_transaction(
        source_account="acct-1",
        source_type="account_history",
        external_id="123",
        transaction_time="2025-01-03T14:30:00+00:00",
        import_start_date="2025-01-01",
        import_end_date="2025-01-31",
        page_offset="0",
        fetched_at="2026-06-10T12:00:00+00:00",
        raw_payload={"nested": {"a": 1, "b": 2}, "executed-at": "2025-01-03T14:30:00+00:00", "id": 123},
        path=db_path,
    )

    rows = journal_db.list_raw_account_transactions({"limit": 10}, db_path)
    assert first == "inserted"
    assert second == "skipped"
    assert len(rows) == 1
    assert rows[0].external_id == "123"
    assert rows[0].raw_hash == journal_db.raw_transaction_hash(payload)
    assert json.loads(rows[0].raw_json) == payload


def test_raw_transaction_uniqueness_is_scoped_by_account(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    payload = {"id": 123}
    common = {
        "source_type": "account_history",
        "external_id": "123",
        "transaction_time": "2025-01-03T14:30:00+00:00",
        "import_start_date": "2025-01-01",
        "import_end_date": "2025-01-31",
        "page_offset": "0",
        "fetched_at": "2026-06-10T12:00:00+00:00",
        "raw_payload": payload,
        "path": db_path,
    }

    assert journal_db.upsert_raw_account_transaction(source_account="acct-1", **common) == "inserted"
    assert journal_db.upsert_raw_account_transaction(source_account="acct-2", **common) == "inserted"

    assert len(journal_db.list_raw_account_transactions({"account": "acct-1", "limit": 10}, db_path)) == 1
    assert len(journal_db.list_raw_account_transactions({"account": "acct-2", "limit": 10}, db_path)) == 1


def test_normalized_history_fill_upsert_is_idempotent_by_raw_id(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    raw = store_raw_transaction(db_path, valid_standard_option_payload())
    fill = normalize_raw_account_transaction(raw, created_at="2026-06-12T12:00:00+00:00")

    assert journal_db.upsert_normalized_history_fill(fill, db_path) == "inserted"
    assert journal_db.upsert_normalized_history_fill(fill, db_path) == "skipped"

    rows = journal_db.list_normalized_history_fills({"limit": 10}, db_path)
    assert len(rows) == 1
    assert rows[0].raw_id == raw.raw_id
    assert rows[0].normalization_status == NORMALIZED


def test_money_movement_rows_become_non_trade(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    raw = store_raw_transaction(
        db_path,
        {
            "id": "deposit-1",
            "transaction-type": "Money Movement",
            "transaction-sub-type": "Deposit",
            "transaction-date": "2025-03-03",
            "value": "1000.00",
        },
    )

    fill = normalize_raw_account_transaction(raw, created_at="2026-06-12T12:00:00+00:00")

    assert fill.normalization_status == NON_TRADE
    assert "Money Movement" in fill.normalization_reason
    assert fill.gross_value == 1000.0


def test_future_option_rows_become_unsupported_instrument(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    raw = store_raw_transaction(
        db_path,
        valid_standard_option_payload(
            **{
                "id": "future-option-1",
                "instrument-type": "Future Option",
                "symbol": "./ESU5 EW4N5 250725P6410",
                "underlying-symbol": "/ESU5",
            }
        ),
    )

    fill = normalize_raw_account_transaction(raw, created_at="2026-06-12T12:00:00+00:00")

    assert fill.normalization_status == UNSUPPORTED_INSTRUMENT
    assert fill.occ_symbol is None
    assert "future options" in fill.normalization_reason


def test_valid_standard_option_row_becomes_normalized_fill(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    raw = store_raw_transaction(db_path, valid_standard_option_payload())

    fill = normalize_raw_account_transaction(raw, created_at="2026-06-12T12:00:00+00:00")

    assert fill.normalization_status == NORMALIZED
    assert fill.source_account == "acct-1"
    assert fill.order_id == "100"
    assert fill.global_order_id == "G100"
    assert fill.leg_count == 1
    assert fill.executed_at == "2025-03-03T15:31:00+00:00"
    assert fill.transaction_date == "2025-03-03"
    assert fill.action == "Buy to Open"
    assert fill.underlying_symbol == "SPY"
    assert fill.occ_symbol == "SPY 250321C00500000"
    assert fill.expiration == "2025-03-21"
    assert fill.strike == 500.0
    assert fill.option_type == "call"
    assert fill.quantity == 2.0
    assert fill.price == 1.23
    assert fill.gross_value == 246.0
    assert fill.net_value == 244.7
    assert fill.commission == 1.0
    assert fill.clearing_fees == 0.1
    assert fill.regulatory_fees == 0.02
    assert fill.proprietary_index_option_fees == 0.0
    assert fill.side == "BUY"
    assert fill.open_close == "OPEN"


def test_buy_sell_open_close_mapping(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    expectations = [
        ("Buy to Open", "BUY", "OPEN"),
        ("Sell to Open", "SELL", "OPEN"),
        ("Buy to Close", "BUY", "CLOSE"),
        ("Sell to Close", "SELL", "CLOSE"),
    ]

    for index, (action, side, open_close) in enumerate(expectations):
        raw = store_raw_transaction(
            db_path,
            valid_standard_option_payload(id=f"txn-{index}", **{"transaction-sub-type": action, "action": action}),
        )
        fill = normalize_raw_account_transaction(raw, created_at="2026-06-12T12:00:00+00:00")
        assert fill.normalization_status == NORMALIZED
        assert fill.side == side
        assert fill.open_close == open_close


def test_malformed_and_missing_symbol_rows_do_not_crash(tmp_path):
    db_path = tmp_path / "history.sqlite3"
    missing_symbol = valid_standard_option_payload(id="missing-symbol")
    missing_symbol.pop("symbol")
    malformed_symbol = valid_standard_option_payload(id="bad-symbol", symbol="NOT-A-STANDARD-OPTION")

    missing_fill = normalize_raw_account_transaction(
        store_raw_transaction(db_path, missing_symbol),
        created_at="2026-06-12T12:00:00+00:00",
    )
    malformed_fill = normalize_raw_account_transaction(
        store_raw_transaction(db_path, malformed_symbol),
        created_at="2026-06-12T12:00:00+00:00",
    )

    assert missing_fill.normalization_status == MISSING_REQUIRED_FIELD
    assert malformed_fill.normalization_status == UNPARSEABLE_SYMBOL


def test_history_normalize_default_uses_100_row_batch(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "history.sqlite3"
    store_standard_raw_transactions(db_path, 101)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    args = build_parser().parse_args(["history-normalize"])
    checklist_module.history_normalize(args)
    output = capsys.readouterr().out

    assert "Batch limit: 100 (default; use --all for every RAW row)" in output
    assert "Read raw rows: 100" in output
    assert len(journal_db.list_normalized_history_fills({"limit": 1000}, db_path)) == 100


def test_history_normalize_limit_processes_requested_batch(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "history.sqlite3"
    store_standard_raw_transactions(db_path, 5)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    args = build_parser().parse_args(["history-normalize", "--limit", "2"])
    checklist_module.history_normalize(args)
    output = capsys.readouterr().out

    assert "Batch limit: 2" in output
    assert "Read raw rows: 2" in output
    assert len(journal_db.list_normalized_history_fills({"limit": 1000}, db_path)) == 2


def test_history_normalize_all_processes_every_raw_row(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "history.sqlite3"
    store_standard_raw_transactions(db_path, 5)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    args = build_parser().parse_args(["history-normalize", "--all"])
    checklist_module.history_normalize(args)
    output = capsys.readouterr().out

    assert "Batch: all RAW rows" in output
    assert "Read raw rows: 5" in output
    assert len(journal_db.list_normalized_history_fills({"limit": 1000}, db_path)) == 5


def test_history_normalize_all_is_idempotent(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "history.sqlite3"
    store_standard_raw_transactions(db_path, 5)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    args = build_parser().parse_args(["history-normalize", "--all"])

    checklist_module.history_normalize(args)
    capsys.readouterr()
    checklist_module.history_normalize(args)
    output = capsys.readouterr().out

    assert "Read raw rows: 5" in output
    assert "Normalized: 0" in output
    assert "Skipped existing: 5" in output
    assert len(journal_db.list_normalized_history_fills({"limit": 1000}, db_path)) == 5


def test_history_normalize_command_does_not_write_trades_or_trade_events(tmp_path, monkeypatch):
    db_path = tmp_path / "history.sqlite3"
    journal_db.init_db(db_path)
    with journal_db.connect(db_path) as conn:
        conn.execute("INSERT INTO trades (trade_id) VALUES ('sentinel-trade')")
        conn.execute(
            "INSERT INTO trade_events (trade_id, timestamp, event_type) VALUES ('sentinel-trade', '2025-01-01', 'NOTE')"
        )
        before = {
            "trades": conn.execute("SELECT COUNT(*) AS count FROM trades").fetchone()["count"],
            "events": conn.execute("SELECT COUNT(*) AS count FROM trade_events").fetchone()["count"],
        }

    store_standard_raw_transactions(db_path, 1)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    args = build_parser().parse_args(["history-normalize", "--all"])
    checklist_module.history_normalize(args)

    with journal_db.connect(db_path) as conn:
        after = {
            "trades": conn.execute("SELECT COUNT(*) AS count FROM trades").fetchone()["count"],
            "events": conn.execute("SELECT COUNT(*) AS count FROM trade_events").fetchone()["count"],
        }
    assert after == before


def test_history_import_parser_accepts_expected_flags():
    args = build_parser().parse_args(
        [
            "history-import",
            "--start-date",
            "2025-01-01",
            "--end-date",
            "2025-12-31",
            "--account",
            "acct",
            "--dry-run",
            "--limit",
            "5",
            "--debug",
        ]
    )

    assert args.command == "history-import"
    assert args.start_date == date(2025, 1, 1)
    assert args.end_date == date(2025, 12, 31)
    assert args.account == "acct"
    assert args.dry_run
    assert args.limit == 5
    assert args.debug


def test_history_raw_parser_accepts_expected_flags():
    args = build_parser().parse_args(
        [
            "history-raw",
            "--limit",
            "10",
            "--account",
            "acct",
            "--status",
            "RAW",
            "--debug",
        ]
    )

    assert args.command == "history-raw"
    assert args.limit == 10
    assert args.account == "acct"
    assert args.status == "RAW"
    assert args.debug


def test_history_normalize_parser_accepts_expected_flags():
    args = build_parser().parse_args(
        [
            "history-normalize",
            "--limit",
            "100",
            "--account",
            "acct",
            "--debug",
        ]
    )

    assert args.command == "history-normalize"
    assert args.limit == 100
    assert not args.all
    assert args.account == "acct"
    assert args.debug


def test_history_normalize_parser_accepts_all_flag():
    args = build_parser().parse_args(["history-normalize", "--all", "--debug"])

    assert args.command == "history-normalize"
    assert args.all
    assert args.limit is None
    assert args.debug


def test_history_normalize_parser_default_batch_is_implicit():
    args = build_parser().parse_args(["history-normalize"])

    assert args.command == "history-normalize"
    assert args.limit is None
    assert not args.all


def test_history_fills_parser_accepts_expected_flags():
    args = build_parser().parse_args(
        [
            "history-fills",
            "--limit",
            "50",
            "--account",
            "acct",
            "--status",
            "NORMALIZED",
            "--debug",
        ]
    )

    assert args.command == "history-fills"
    assert args.limit == 50
    assert args.account == "acct"
    assert args.status == "NORMALIZED"
    assert args.debug
