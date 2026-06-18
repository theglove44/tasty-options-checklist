import json
from collections import Counter

from journal import db as journal_db
from journal.history_journal_audit import (
    CASHFLOW_MISMATCH,
    JOURNAL_ONLY,
    LOW_CONFIDENCE_IGNORED,
    MATCHED_TO_JOURNAL,
    MISSING_FROM_JOURNAL,
    POSSIBLE_ADJUSTMENT_REVIEW,
    STATUS_MISMATCH,
    STRATEGY_MISMATCH,
    build_history_journal_audit,
)
from journal.history_lifecycle_matches_preview import build_history_lifecycle_match_audit
from journal.history_lifecycle_preview import build_history_lifecycle_previews
from journal.models import JournalTrade, NormalizedHistoryFill, TradeEvent
import tasty_checklist as checklist_module
from tasty_checklist import build_parser


def fill(
    raw_id,
    *,
    account="acct-1",
    order_id="order-1",
    executed_at="2025-03-03T15:31:00+00:00",
    underlying="SPY",
    expiration="2025-03-21",
    option_type="put",
    strike=500.0,
    side="SELL",
    open_close="OPEN",
    quantity=1.0,
    status="NORMALIZED",
    gross_value=100.0,
    net_value=99.0,
):
    return NormalizedHistoryFill(
        fill_id=None,
        raw_id=raw_id,
        source_account=account,
        external_id=str(raw_id),
        order_id=order_id,
        global_order_id=f"global-{order_id}",
        executed_at=executed_at,
        transaction_date="2025-03-03",
        transaction_type="Trade",
        transaction_sub_type=f"{side.title()} to {open_close.title()}",
        action=f"{side.title()} to {open_close.title()}",
        instrument_type="Equity Option",
        symbol=f"{underlying} 250321{'C' if option_type == 'call' else 'P'}{int(strike * 1000):08d}",
        underlying_symbol=underlying,
        occ_symbol=f"{underlying} 250321{'C' if option_type == 'call' else 'P'}{int(strike * 1000):08d}",
        expiration=expiration,
        strike=strike,
        option_type=option_type,
        quantity=quantity,
        price=1.0,
        gross_value=gross_value,
        net_value=net_value,
        open_close=open_close,
        side=side,
        normalization_status=status,
        created_at="2026-06-15T12:00:00+00:00",
    )


def put_credit_open(order_id="open-put", executed_at="2025-03-03T15:31:00+00:00", raw_start=1):
    return [
        fill(raw_start, order_id=order_id, executed_at=executed_at, strike=500, side="SELL", net_value=119),
        fill(raw_start + 1, order_id=order_id, executed_at=executed_at, strike=495, side="BUY", net_value=-31),
    ]


def put_credit_close(order_id="close-put", executed_at="2025-03-04T15:31:00+00:00", raw_start=10):
    return [
        fill(raw_start, order_id=order_id, executed_at=executed_at, strike=500, side="BUY", open_close="CLOSE", net_value=-41),
        fill(raw_start + 1, order_id=order_id, executed_at=executed_at, strike=495, side="SELL", open_close="CLOSE", net_value=9),
    ]


def history_rows(fills):
    previews = build_history_lifecycle_previews(fills)
    return build_history_lifecycle_match_audit(previews).rows


def leg(option_type, strike, side, quantity=1):
    return {
        "symbol": f"SPY 250321{'C' if option_type == 'call' else 'P'}{int(strike * 1000):08d}",
        "streamer_symbol": None,
        "underlying": "SPY",
        "expiration": "2025-03-21",
        "option_type": option_type,
        "strike": strike,
        "quantity": quantity if side == "BUY" else -quantity,
        "average_open_price": 1.0,
        "multiplier": 100,
    }


def put_credit_legs():
    return json.dumps(
        [
            leg("put", 495, "BUY"),
            leg("put", 500, "SELL"),
        ],
        separators=(",", ":"),
        sort_keys=True,
    )


def journal_trade(
    *,
    trade_id="journal-put",
    account="acct-1",
    symbol="SPY",
    expiration="2025-03-21",
    strategy="put-credit-spread",
    opened_at="2025-03-03T15:31:00+00:00",
    closed_at="2025-03-04T15:31:00+00:00",
    status="CLOSED",
    realised_pnl=56.0,
    legs_json=None,
):
    return JournalTrade(
        trade_id=trade_id,
        opened_at=opened_at,
        closed_at=closed_at,
        symbol=symbol,
        strategy_type=strategy,
        expiration=expiration,
        dte_at_entry=18,
        quantity=1,
        strikes="500/495P",
        entry_credit=0.88,
        exit_debit=0.32,
        max_risk=412.0,
        realised_pnl=realised_pnl,
        pnl_pct_of_max=None if realised_pnl is None else realised_pnl / 412.0,
        winner=None if realised_pnl is None else realised_pnl > 0,
        status=status,
        source_account=account,
        legs_json=put_credit_legs() if legs_json is None else legs_json,
        net_opening_cashflow=88.0,
        net_closing_cashflow=-32.0,
        opening_side="CREDIT",
    )


def write_fills(db_path, fills):
    journal_db.init_db(db_path)
    for item in fills:
        journal_db.upsert_normalized_history_fill(item, db_path)


def status_counts(audit):
    return Counter(row.audit_status for row in audit.rows)


def test_clean_historical_lifecycle_matches_existing_journal_trade():
    audit = build_history_journal_audit(
        history_rows([*put_credit_open(), *put_credit_close()]),
        [journal_trade()],
    )

    assert status_counts(audit) == Counter({MATCHED_TO_JOURNAL: 1})
    row = audit.rows[0]
    assert row.history_audit_cashflow == 56.0
    assert row.journal_realised_pnl == 56.0
    assert row.confidence == "HIGH"


def test_historical_lifecycle_missing_from_journal():
    audit = build_history_journal_audit(history_rows([*put_credit_open(), *put_credit_close()]), [])

    assert status_counts(audit) == Counter({MISSING_FROM_JOURNAL: 1})


def test_journal_trade_with_no_history_match_becomes_journal_only():
    audit = build_history_journal_audit([], [journal_trade()])

    assert status_counts(audit) == Counter({JOURNAL_ONLY: 1})
    assert audit.rows[0].journal_trade_id == "journal-put"


def test_strategy_mismatch_is_detected():
    audit = build_history_journal_audit(
        history_rows([*put_credit_open(), *put_credit_close()]),
        [journal_trade(strategy="put-debit-spread")],
    )

    assert status_counts(audit) == Counter({STRATEGY_MISMATCH: 1})
    assert "history strategy put credit spread differs" in audit.rows[0].reason


def test_status_mismatch_is_detected():
    audit = build_history_journal_audit(
        history_rows([*put_credit_open(), *put_credit_close()]),
        [journal_trade(status="OPEN", closed_at=None, realised_pnl=None)],
    )

    assert status_counts(audit) == Counter({STATUS_MISMATCH: 1})
    assert "history expected CLOSED" in audit.rows[0].reason


def test_cashflow_mismatch_is_detected_without_overwrite():
    trade = journal_trade(realised_pnl=10.0)

    audit = build_history_journal_audit(history_rows([*put_credit_open(), *put_credit_close()]), [trade])

    assert status_counts(audit) == Counter({CASHFLOW_MISMATCH: 1})
    assert audit.rows[0].history_audit_cashflow == 56.0
    assert audit.rows[0].journal_realised_pnl == 10.0
    assert trade.realised_pnl == 10.0


def test_possible_adjustment_becomes_possible_adjustment_review():
    audit = build_history_journal_audit(
        history_rows(
            [
                fill(1, order_id="418050153", underlying="CSCO", strike=69, side="SELL", open_close="OPEN", net_value=119),
                fill(2, order_id="418050153", underlying="CSCO", strike=67.5, side="BUY", open_close="OPEN", net_value=-41),
                fill(3, order_id="418050153", underlying="CSCO", strike=62.5, side="BUY", open_close="CLOSE", net_value=-21),
                fill(4, order_id="418050153", underlying="CSCO", strike=60, side="SELL", open_close="CLOSE", net_value=9),
            ]
        ),
        [],
    )

    assert status_counts(audit) == Counter({POSSIBLE_ADJUSTMENT_REVIEW: 1})


def test_low_confidence_history_rows_are_flagged_safely():
    audit = build_history_journal_audit(
        history_rows(
            [
                fill(1, order_id="complex", strike=500, side="SELL", open_close="OPEN"),
                fill(2, order_id="complex", option_type="call", strike=505, side="SELL", open_close="OPEN"),
                fill(3, order_id="complex", option_type="call", strike=510, side="BUY", open_close="OPEN"),
            ]
        ),
        [],
    )

    assert status_counts(audit) == Counter({LOW_CONFIDENCE_IGNORED: 1})


def test_history_journal_audit_parser_accepts_command():
    args = build_parser().parse_args(["history-journal-audit", "--debug"])

    assert args.command == "history-journal-audit"
    assert args.debug


def test_history_journal_audit_parser_accepts_filters():
    args = build_parser().parse_args(
        [
            "history-journal-audit",
            "--underlying",
            "SPX",
            "--strategy",
            "put credit spread",
            "--status",
            "MATCHED_TO_JOURNAL",
            "--limit",
            "50",
            "--debug",
        ]
    )

    assert args.underlying == "SPX"
    assert args.strategy == "put credit spread"
    assert args.status == "MATCHED_TO_JOURNAL"
    assert args.limit == 50
    assert args.debug


def test_history_journal_audit_filters_rows():
    audit = build_history_journal_audit(
        history_rows([*put_credit_open(), *put_credit_close()]),
        [journal_trade()],
    )
    args = build_parser().parse_args(
        [
            "history-journal-audit",
            "--underlying",
            "SPY",
            "--strategy",
            "put credit spread",
            "--status",
            "MATCHED_TO_JOURNAL",
            "--limit",
            "1",
        ]
    )

    rows = checklist_module.filter_history_journal_audit_rows(audit.rows, args)

    assert len(rows) == 1
    assert rows[0].audit_status == MATCHED_TO_JOURNAL
    assert rows[0].underlying == "SPY"


def test_history_journal_audit_command_does_not_write_trades(tmp_path, monkeypatch):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path, [*put_credit_open(), *put_credit_close()])
    journal_db.upsert_trade(journal_trade(realised_pnl=10.0), db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    with journal_db.connect(db_path) as conn:
        before = conn.execute("SELECT trade_id, realised_pnl FROM trades").fetchall()

    args = build_parser().parse_args(["history-journal-audit", "--debug"])
    checklist_module.history_journal_audit(args)

    with journal_db.connect(db_path) as conn:
        after = conn.execute("SELECT trade_id, realised_pnl FROM trades").fetchall()
    assert [tuple(row) for row in after] == [tuple(row) for row in before]


def test_history_journal_audit_command_does_not_write_trade_events(tmp_path, monkeypatch):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path, [*put_credit_open(), *put_credit_close()])
    journal_db.upsert_trade(journal_trade(), db_path)
    event_id = journal_db.add_trade_event(
        TradeEvent(
            event_id=None,
            trade_id="journal-put",
            timestamp="2025-03-04T15:31:00+00:00",
            event_type="NOTE",
        ),
        db_path,
    )
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    with journal_db.connect(db_path) as conn:
        before = conn.execute("SELECT COUNT(*) AS count FROM trade_events").fetchone()["count"]

    args = build_parser().parse_args(["history-journal-audit", "--debug"])
    checklist_module.history_journal_audit(args)

    with journal_db.connect(db_path) as conn:
        after = conn.execute("SELECT COUNT(*) AS count FROM trade_events").fetchone()["count"]
    assert event_id == 1
    assert after == before
