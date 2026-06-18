from collections import Counter

from journal import db as journal_db
from journal.history_lifecycle_matches_preview import (
    AMBIGUOUS,
    CLOSE_UNMATCHED,
    IGNORED_LOW_CONFIDENCE,
    MATCHED,
    OPEN_UNMATCHED,
    POSSIBLE_ADJUSTMENT,
    build_history_lifecycle_match_audit,
)
from journal.history_lifecycle_preview import build_history_lifecycle_previews
from journal.models import NormalizedHistoryFill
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


def build_audit(fills):
    previews = build_history_lifecycle_previews(fills)
    return build_history_lifecycle_match_audit(previews)


def status_counts(audit):
    return Counter(row.status for row in audit.rows)


def rows_with_status(audit, status):
    return [row for row in audit.rows if row.status == status]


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


def write_fills(db_path, fills):
    journal_db.init_db(db_path)
    for item in fills:
        journal_db.upsert_normalized_history_fill(item, db_path)


def test_put_credit_spread_open_close_match():
    audit = build_audit([*put_credit_open(), *put_credit_close()])

    assert status_counts(audit) == Counter({MATCHED: 1})
    row = audit.rows[0]
    assert row.strategy == "put credit spread"
    assert row.open_order_id == "open-put"
    assert row.close_order_id == "close-put"
    assert row.open_cashflow == 88.0
    assert row.close_cashflow == -32.0
    assert row.audit_net_cashflow == 56.0
    assert row.confidence == "HIGH"


def test_call_credit_spread_open_close_match():
    audit = build_audit(
        [
            fill(1, order_id="open-call", option_type="call", strike=505, side="SELL", net_value=119),
            fill(2, order_id="open-call", option_type="call", strike=510, side="BUY", net_value=-31),
            fill(3, order_id="close-call", executed_at="2025-03-04T15:31:00+00:00", option_type="call", strike=505, side="BUY", open_close="CLOSE", net_value=-41),
            fill(4, order_id="close-call", executed_at="2025-03-04T15:31:00+00:00", option_type="call", strike=510, side="SELL", open_close="CLOSE", net_value=9),
        ]
    )

    assert status_counts(audit) == Counter({MATCHED: 1})
    assert audit.rows[0].strategy == "call credit spread"


def test_iron_condor_open_close_match():
    audit = build_audit(
        [
            fill(1, order_id="open-ic", strike=500, side="SELL", net_value=80),
            fill(2, order_id="open-ic", strike=495, side="BUY", net_value=-20),
            fill(3, order_id="open-ic", option_type="call", strike=505, side="SELL", net_value=70),
            fill(4, order_id="open-ic", option_type="call", strike=510, side="BUY", net_value=-15),
            fill(5, order_id="close-ic", executed_at="2025-03-04T15:31:00+00:00", strike=500, side="BUY", open_close="CLOSE", net_value=-30),
            fill(6, order_id="close-ic", executed_at="2025-03-04T15:31:00+00:00", strike=495, side="SELL", open_close="CLOSE", net_value=5),
            fill(7, order_id="close-ic", executed_at="2025-03-04T15:31:00+00:00", option_type="call", strike=505, side="BUY", open_close="CLOSE", net_value=-25),
            fill(8, order_id="close-ic", executed_at="2025-03-04T15:31:00+00:00", option_type="call", strike=510, side="SELL", open_close="CLOSE", net_value=4),
        ]
    )

    assert status_counts(audit) == Counter({MATCHED: 1})
    row = audit.rows[0]
    assert row.strategy == "iron condor"
    assert row.audit_net_cashflow == 69.0


def test_single_long_call_open_close_match():
    audit = build_audit(
        [
            fill(1, order_id="open-long-call", option_type="call", strike=500, side="BUY", net_value=-100),
            fill(2, order_id="close-long-call", executed_at="2025-03-04T15:31:00+00:00", option_type="call", strike=500, side="SELL", open_close="CLOSE", net_value=130),
        ]
    )

    assert status_counts(audit) == Counter({MATCHED: 1})
    row = audit.rows[0]
    assert row.strategy == "single long call"
    assert row.audit_net_cashflow == 30.0


def test_unmatched_open_remains_open_unmatched():
    audit = build_audit(put_credit_open())

    assert status_counts(audit) == Counter({OPEN_UNMATCHED: 1})
    row = audit.rows[0]
    assert row.open_order_id == "open-put"
    assert "open order open-put" in row.reason
    assert "2025-03-03T15:31:00+00:00" in row.reason
    assert "SPY 2025-03-21" in row.reason
    assert "put credit spread" in row.reason
    assert "SELL 500P" in row.reason


def test_unmatched_close_remains_close_unmatched():
    audit = build_audit(put_credit_close())

    assert status_counts(audit) == Counter({CLOSE_UNMATCHED: 1})
    row = audit.rows[0]
    assert row.close_order_id == "close-put"
    assert row.confidence != "LOW"
    assert "close order close-put" in row.reason
    assert "2025-03-04T15:31:00+00:00" in row.reason
    assert "SPY 2025-03-21" in row.reason
    assert "put credit spread" in row.reason
    assert "BUY 500P" in row.reason


def test_mixed_open_close_order_becomes_possible_adjustment():
    audit = build_audit(
        [
            fill(1, order_id="418050153", underlying="CSCO", strike=69, side="SELL", open_close="OPEN", net_value=119),
            fill(2, order_id="418050153", underlying="CSCO", strike=67.5, side="BUY", open_close="OPEN", net_value=-41),
            fill(3, order_id="418050153", underlying="CSCO", strike=62.5, side="BUY", open_close="CLOSE", net_value=-21),
            fill(4, order_id="418050153", underlying="CSCO", strike=60, side="SELL", open_close="CLOSE", net_value=9),
        ]
    )

    assert status_counts(audit) == Counter({POSSIBLE_ADJUSTMENT: 1})
    row = audit.rows[0]
    assert row.confidence == "LOW"
    assert "-".join(row.leg_summaries)
    assert "SELL OPEN 69 put" in row.leg_summaries
    assert "BUY CLOSE 62.5 put" in row.leg_summaries


def test_quantity_mismatched_vertical_explains_why_it_is_ignored():
    audit = build_audit(
        [
            fill(1, order_id="405211561", underlying="XSP", expiration="2025-09-09", strike=635, side="BUY", open_close="CLOSE", quantity=2, net_value=-110.25),
            fill(2, order_id="405211561", underlying="XSP", expiration="2025-09-09", strike=632, side="SELL", open_close="CLOSE", quantity=1, net_value=36.88),
        ]
    )

    assert status_counts(audit) == Counter({IGNORED_LOW_CONFIDENCE: 1})
    row = audit.rows[0]
    assert row.close_order_id == "405211561"
    assert row.confidence == "LOW"
    assert "leg quantity mismatch prevents clean vertical matching" in row.reason
    assert "clean two-leg vertical spread" not in row.reason


def test_ambiguous_multiple_possible_closes_becomes_ambiguous():
    audit = build_audit(
        [
            *put_credit_open(),
            *put_credit_close(order_id="close-put-a", executed_at="2025-03-04T15:31:00+00:00", raw_start=10),
            *put_credit_close(order_id="close-put-b", executed_at="2025-03-05T15:31:00+00:00", raw_start=20),
        ]
    )

    assert status_counts(audit) == Counter({AMBIGUOUS: 1})
    row = rows_with_status(audit, AMBIGUOUS)[0]
    assert "close-put-a" in row.reason
    assert "close-put-b" in row.reason


def test_low_confidence_unknown_complex_is_not_forced_into_match():
    audit = build_audit(
        [
            fill(1, order_id="open-complex", strike=500, side="SELL", open_close="OPEN"),
            fill(2, order_id="open-complex", option_type="call", strike=505, side="SELL", open_close="OPEN"),
            fill(3, order_id="open-complex", option_type="call", strike=510, side="BUY", open_close="OPEN"),
            fill(4, order_id="close-complex", executed_at="2025-03-04T15:31:00+00:00", strike=500, side="BUY", open_close="CLOSE"),
            fill(5, order_id="close-complex", executed_at="2025-03-04T15:31:00+00:00", option_type="call", strike=505, side="BUY", open_close="CLOSE"),
            fill(6, order_id="close-complex", executed_at="2025-03-04T15:31:00+00:00", option_type="call", strike=510, side="SELL", open_close="CLOSE"),
        ]
    )

    assert status_counts(audit) == Counter({IGNORED_LOW_CONFIDENCE: 2})
    assert MATCHED not in status_counts(audit)


def test_history_lifecycle_matches_preview_parser_accepts_command_and_filters():
    args = build_parser().parse_args(
        [
            "history-lifecycle-matches-preview",
            "--underlying",
            "SPX",
            "--strategy",
            "put credit spread",
            "--status",
            "OPEN_MATCHED",
            "--confidence",
            "LOW",
            "--order-id",
            "418050153",
            "--limit",
            "50",
            "--debug",
        ]
    )

    assert args.command == "history-lifecycle-matches-preview"
    assert args.underlying == "SPX"
    assert args.strategy == "put credit spread"
    assert args.status == "OPEN_MATCHED"
    assert args.confidence == "LOW"
    assert args.order_id == "418050153"
    assert args.limit == 50
    assert args.debug


def test_history_lifecycle_matches_preview_order_id_filter_outputs_related_rows():
    audit = build_audit(
        [
            *put_credit_open(order_id="open-put"),
            *put_credit_close(order_id="close-put"),
            fill(20, order_id="other-order", underlying="QQQ", option_type="call", strike=505, side="SELL"),
            fill(21, order_id="other-order", underlying="QQQ", option_type="call", strike=510, side="BUY"),
        ]
    )
    args = build_parser().parse_args(["history-lifecycle-matches-preview", "--order-id", "close-put", "--debug"])

    rows = checklist_module.filter_history_lifecycle_match_rows(audit.rows, args)

    assert len(rows) == 1
    assert rows[0].status == MATCHED
    assert rows[0].open_order_id == "open-put"
    assert rows[0].close_order_id == "close-put"


def test_history_lifecycle_matches_preview_order_id_command_prints_detail(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "history.sqlite3"
    write_fills(
        db_path,
        [
            fill(1, order_id="418050153", underlying="CSCO", strike=69, side="SELL", open_close="OPEN", net_value=119),
            fill(2, order_id="418050153", underlying="CSCO", strike=67.5, side="BUY", open_close="OPEN", net_value=-41),
            fill(3, order_id="418050153", underlying="CSCO", strike=62.5, side="BUY", open_close="CLOSE", net_value=-21),
            fill(4, order_id="418050153", underlying="CSCO", strike=60, side="SELL", open_close="CLOSE", net_value=9),
            *put_credit_open(order_id="other-order", raw_start=10),
        ],
    )
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    args = build_parser().parse_args(["history-lifecycle-matches-preview", "--order-id", "418050153", "--debug"])
    checklist_module.history_lifecycle_matches_preview(args)
    output = capsys.readouterr().out

    assert "Displayed: 1" in output
    assert "Open order: 418050153" in output
    assert "Close order: 418050153" in output
    assert "- SELL OPEN 69 put" in output
    assert "No journal rows were changed." in output


def test_history_lifecycle_matches_preview_filters_rows():
    audit = build_audit(
        [
            *put_credit_open(),
            *put_credit_close(),
            fill(20, order_id="open-call", underlying="QQQ", option_type="call", strike=505, side="SELL"),
            fill(21, order_id="open-call", underlying="QQQ", option_type="call", strike=510, side="BUY"),
        ]
    )
    args = build_parser().parse_args(
        [
            "history-lifecycle-matches-preview",
            "--underlying",
            "SPY",
            "--strategy",
            "put credit spread",
            "--status",
            "OPEN_MATCHED",
            "--confidence",
            "HIGH",
            "--limit",
            "1",
        ]
    )

    rows = checklist_module.filter_history_lifecycle_match_rows(audit.rows, args)

    assert len(rows) == 1
    assert rows[0].status == MATCHED
    assert rows[0].underlying == "SPY"
    assert rows[0].strategy == "put credit spread"


def test_history_lifecycle_matches_preview_command_does_not_write_trades(tmp_path, monkeypatch):
    db_path = tmp_path / "history.sqlite3"
    journal_db.init_db(db_path)
    with journal_db.connect(db_path) as conn:
        conn.execute("INSERT INTO trades (trade_id) VALUES ('sentinel-trade')")
        before = conn.execute("SELECT COUNT(*) AS count FROM trades").fetchone()["count"]
    write_fills(db_path, [*put_credit_open(), *put_credit_close()])
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    args = build_parser().parse_args(["history-lifecycle-matches-preview", "--debug"])
    checklist_module.history_lifecycle_matches_preview(args)

    with journal_db.connect(db_path) as conn:
        after = conn.execute("SELECT COUNT(*) AS count FROM trades").fetchone()["count"]
    assert after == before


def test_history_lifecycle_matches_preview_command_does_not_write_trade_events(tmp_path, monkeypatch):
    db_path = tmp_path / "history.sqlite3"
    journal_db.init_db(db_path)
    with journal_db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO trade_events (trade_id, timestamp, event_type) VALUES ('sentinel-trade', '2025-01-01', 'NOTE')"
        )
        before = conn.execute("SELECT COUNT(*) AS count FROM trade_events").fetchone()["count"]
    write_fills(db_path, [*put_credit_open(), *put_credit_close()])
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    args = build_parser().parse_args(["history-lifecycle-matches-preview", "--debug"])
    checklist_module.history_lifecycle_matches_preview(args)

    with journal_db.connect(db_path) as conn:
        after = conn.execute("SELECT COUNT(*) AS count FROM trade_events").fetchone()["count"]
    assert after == before
