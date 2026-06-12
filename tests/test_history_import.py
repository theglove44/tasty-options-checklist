import json
from datetime import date

from journal import db as journal_db
from tasty_checklist import build_parser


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
