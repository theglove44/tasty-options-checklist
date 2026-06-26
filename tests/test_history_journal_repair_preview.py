from collections import Counter
import json
import re

from rich.console import Console

from journal import db as journal_db
from journal.history_journal_audit import (
    CASHFLOW_MISMATCH,
    LOW_CONFIDENCE_IGNORED,
    MATCHED_TO_JOURNAL,
    MISSING_FROM_JOURNAL,
    POSSIBLE_ADJUSTMENT_REVIEW,
    HistoryJournalAuditRow,
)
from journal.history_journal_repair_preview import (
    CREATE_CANDIDATE,
    IGNORE_LOW_CONFIDENCE,
    NO_ACTION,
    REVIEW_ADJUSTMENT,
    REVIEW_EXISTING,
    build_history_journal_suggestion_preview,
)
from journal.models import JournalTrade, NormalizedHistoryFill, TradeEvent
import tasty_checklist as checklist_module
from tasty_checklist import build_parser


def audit_row(
    audit_status,
    *,
    audit_id=1,
    confidence="HIGH",
    history_strategy="put credit spread",
    journal_strategy=None,
    history_open_time="2025-03-03T15:31:00+00:00",
    history_close_time="2025-03-04T15:31:00+00:00",
    history_open_order="open-put",
    history_close_order="close-put",
    history_audit_cashflow=56.0,
    history_opening_cashflow=88.0,
    history_closing_cashflow=-32.0,
    history_legs_json=None,
    journal_trade_id=None,
    journal_status=None,
    reason="test Stage 6 finding",
):
    legs_json = history_legs_json or json.dumps(
        [
            {
                "symbol": "",
                "streamer_symbol": None,
                "underlying": "SPY",
                "expiration": "2025-03-21",
                "option_type": "put",
                "strike": 495.0,
                "quantity": 1.0,
                "average_open_price": None,
                "multiplier": 100,
            },
            {
                "symbol": "",
                "streamer_symbol": None,
                "underlying": "SPY",
                "expiration": "2025-03-21",
                "option_type": "put",
                "strike": 500.0,
                "quantity": -1.0,
                "average_open_price": None,
                "multiplier": 100,
            },
        ],
        separators=(",", ":"),
        sort_keys=True,
    )
    return HistoryJournalAuditRow(
        audit_id=audit_id,
        account="acct-1",
        underlying="SPY",
        expiration="2025-03-21",
        history_strategy=history_strategy,
        journal_strategy=journal_strategy,
        audit_status=audit_status,
        history_open_time=history_open_time,
        journal_open_time=history_open_time if journal_trade_id else None,
        history_close_time=history_close_time,
        journal_close_time=history_close_time if journal_trade_id else None,
        history_open_order=history_open_order,
        history_close_order=history_close_order,
        history_audit_cashflow=history_audit_cashflow,
        journal_realised_pnl=history_audit_cashflow if journal_trade_id else None,
        journal_status=journal_status,
        confidence=confidence,
        reason=reason,
        history_match_id=1,
        journal_trade_id=journal_trade_id,
        history_opening_cashflow=history_opening_cashflow,
        history_closing_cashflow=history_closing_cashflow,
        history_legs_json=legs_json,
    )


def fill(
    raw_id,
    *,
    order_id,
    executed_at,
    strike,
    side,
    open_close,
    net_value,
):
    return NormalizedHistoryFill(
        fill_id=None,
        raw_id=raw_id,
        source_account="acct-1",
        external_id=str(raw_id),
        order_id=order_id,
        global_order_id=f"global-{order_id}",
        executed_at=executed_at,
        transaction_date=executed_at[:10],
        transaction_type="Trade",
        transaction_sub_type=f"{side.title()} to {open_close.title()}",
        action=f"{side.title()} to {open_close.title()}",
        instrument_type="Equity Option",
        symbol=f"SPY 250321P{int(strike * 1000):08d}",
        underlying_symbol="SPY",
        occ_symbol=f"SPY 250321P{int(strike * 1000):08d}",
        expiration="2025-03-21",
        strike=strike,
        option_type="put",
        quantity=1.0,
        price=1.0,
        gross_value=net_value,
        net_value=net_value,
        open_close=open_close,
        side=side,
        normalization_status="NORMALIZED",
        created_at="2026-06-24T12:00:00+00:00",
    )


def lifecycle_fills():
    return [
        fill(
            1,
            order_id="open-put",
            executed_at="2025-03-03T15:31:00+00:00",
            strike=500,
            side="SELL",
            open_close="OPEN",
            net_value=119,
        ),
        fill(
            2,
            order_id="open-put",
            executed_at="2025-03-03T15:31:00+00:00",
            strike=495,
            side="BUY",
            open_close="OPEN",
            net_value=-31,
        ),
        fill(
            3,
            order_id="close-put",
            executed_at="2025-03-04T15:31:00+00:00",
            strike=500,
            side="BUY",
            open_close="CLOSE",
            net_value=-41,
        ),
        fill(
            4,
            order_id="close-put",
            executed_at="2025-03-04T15:31:00+00:00",
            strike=495,
            side="SELL",
            open_close="CLOSE",
            net_value=9,
        ),
    ]


def journal_trade(realised_pnl=56.0):
    return JournalTrade(
        trade_id="journal-put",
        opened_at="2025-03-03T15:31:00+00:00",
        closed_at="2025-03-04T15:31:00+00:00",
        symbol="SPY",
        strategy_type="put-credit-spread",
        expiration="2025-03-21",
        dte_at_entry=18,
        quantity=1,
        strikes="500/495P",
        entry_credit=0.88,
        exit_debit=0.32,
        max_risk=412.0,
        realised_pnl=realised_pnl,
        pnl_pct_of_max=realised_pnl / 412.0,
        winner=realised_pnl > 0,
        status="CLOSED",
        source_account="acct-1",
        legs_json=(
            '[{"option_type":"put","quantity":1,"strike":495},'
            '{"option_type":"put","quantity":-1,"strike":500}]'
        ),
        net_opening_cashflow=88.0,
        net_closing_cashflow=-32.0,
        opening_side="CREDIT",
    )


def write_fills(db_path):
    journal_db.init_db(db_path)
    for item in lifecycle_fills():
        journal_db.upsert_normalized_history_fill(item, db_path)


def action_counts(preview):
    return Counter(row.action for row in preview.rows)


def suggestion_by_open_order(preview, open_order):
    return next(row for row in preview.rows if row.history_open_order == open_order)


def test_missing_high_confidence_history_becomes_create_candidate():
    preview = build_history_journal_suggestion_preview([audit_row(MISSING_FROM_JOURNAL)])

    assert action_counts(preview) == Counter({CREATE_CANDIDATE: 1})
    suggestion = preview.rows[0]
    assert re.fullmatch(r"SUG-[0-9A-F]{12}", suggestion.suggestion_id)
    assert suggestion.confidence == "HIGH"
    assert suggestion.journal_status == "CLOSED"
    assert suggestion.history_audit_cashflow == 56.0


def test_clean_history_journal_match_becomes_no_action():
    preview = build_history_journal_suggestion_preview(
        [
            audit_row(
                MATCHED_TO_JOURNAL,
                journal_trade_id="journal-put",
                journal_status="CLOSED",
            )
        ]
    )

    assert action_counts(preview) == Counter({NO_ACTION: 1})


def test_journal_history_mismatch_becomes_review_existing():
    preview = build_history_journal_suggestion_preview(
        [
            audit_row(
                CASHFLOW_MISMATCH,
                confidence="MEDIUM",
                journal_trade_id="journal-put",
                journal_status="CLOSED",
                reason="history_audit_cashflow differs from the existing journal value",
            )
        ]
    )

    assert action_counts(preview) == Counter({REVIEW_EXISTING: 1})
    assert "differs" in preview.rows[0].reason


def test_possible_adjustment_becomes_review_adjustment():
    preview = build_history_journal_suggestion_preview(
        [audit_row(POSSIBLE_ADJUSTMENT_REVIEW, confidence="LOW")]
    )

    assert action_counts(preview) == Counter({REVIEW_ADJUSTMENT: 1})


def test_low_confidence_history_becomes_ignore_low_confidence():
    preview = build_history_journal_suggestion_preview(
        [
            audit_row(
                LOW_CONFIDENCE_IGNORED,
                confidence="LOW",
                history_strategy="unknown complex",
                history_audit_cashflow=None,
            )
        ]
    )

    assert action_counts(preview) == Counter({IGNORE_LOW_CONFIDENCE: 1})
    assert "No action is recommended" in preview.rows[0].suggested_next_step


def test_suggestion_id_is_stable_across_repeated_builds_and_order_changes():
    candidate_a = audit_row(
        MISSING_FROM_JOURNAL,
        audit_id=1,
        history_open_order="open-a",
        history_close_order="close-a",
    )
    candidate_b = audit_row(
        MISSING_FROM_JOURNAL,
        audit_id=2,
        history_open_order="open-b",
        history_close_order="close-b",
    )

    first = build_history_journal_suggestion_preview([candidate_a, candidate_b])
    second = build_history_journal_suggestion_preview([candidate_a, candidate_b])
    reversed_preview = build_history_journal_suggestion_preview([candidate_b, candidate_a])

    assert suggestion_by_open_order(first, "open-a").suggestion_id == suggestion_by_open_order(
        second,
        "open-a",
    ).suggestion_id
    assert suggestion_by_open_order(first, "open-a").suggestion_id == suggestion_by_open_order(
        reversed_preview,
        "open-a",
    ).suggestion_id
    assert suggestion_by_open_order(first, "open-b").suggestion_id == suggestion_by_open_order(
        reversed_preview,
        "open-b",
    ).suggestion_id


def test_suggestion_id_is_stable_after_unrelated_candidate_is_marked_imported():
    candidate_a = audit_row(
        MISSING_FROM_JOURNAL,
        audit_id=1,
        history_open_order="open-a",
        history_close_order="close-a",
    )
    candidate_b_missing = audit_row(
        MISSING_FROM_JOURNAL,
        audit_id=2,
        history_open_order="open-b",
        history_close_order="close-b",
    )
    candidate_b_imported = audit_row(
        MATCHED_TO_JOURNAL,
        audit_id=2,
        history_open_order="open-b",
        history_close_order="close-b",
        journal_trade_id="journal-b",
        journal_status="CLOSED",
    )

    before = build_history_journal_suggestion_preview([candidate_a, candidate_b_missing])
    after = build_history_journal_suggestion_preview([candidate_a, candidate_b_imported])

    assert suggestion_by_open_order(before, "open-a").suggestion_id == suggestion_by_open_order(
        after,
        "open-a",
    ).suggestion_id
    assert suggestion_by_open_order(before, "open-b").suggestion_id == suggestion_by_open_order(
        after,
        "open-b",
    ).suggestion_id


def test_history_journal_repair_preview_parser_accepts_command():
    args = build_parser().parse_args(["history-journal-repair-preview", "--debug"])

    assert args.command == "history-journal-repair-preview"
    assert args.debug


def test_history_journal_repair_preview_parser_accepts_filters():
    args = build_parser().parse_args(
        [
            "history-journal-repair-preview",
            "--suggestion-id",
            "SUG-ABCDEF123456",
            "--action",
            "CREATE_CANDIDATE",
            "--underlying",
            "SPX",
            "--confidence",
            "HIGH",
            "--limit",
            "50",
            "--debug",
        ]
    )

    assert args.suggestion_id == "SUG-ABCDEF123456"
    assert args.action == "CREATE_CANDIDATE"
    assert args.underlying == "SPX"
    assert args.confidence == "HIGH"
    assert args.limit == 50
    assert args.debug


def test_history_journal_repair_preview_filters_suggestions():
    preview = build_history_journal_suggestion_preview(
        [
            audit_row(MISSING_FROM_JOURNAL),
            audit_row(
                MATCHED_TO_JOURNAL,
                audit_id=2,
                history_open_order="open-b",
                history_close_order="close-b",
                journal_trade_id="journal-put",
            ),
        ]
    )
    args = build_parser().parse_args(
        [
            "history-journal-repair-preview",
            "--action",
            "CREATE_CANDIDATE",
            "--underlying",
            "SPY",
            "--confidence",
            "HIGH",
            "--limit",
            "1",
        ]
    )

    displayed = checklist_module.filter_history_journal_suggestions(preview.rows, args)

    assert len(displayed) == 1
    assert displayed[0].action == CREATE_CANDIDATE


def test_history_journal_repair_preview_filters_do_not_change_suggestion_ids():
    preview = build_history_journal_suggestion_preview(
        [
            audit_row(MISSING_FROM_JOURNAL, history_open_order="open-a", history_close_order="close-a"),
            audit_row(MATCHED_TO_JOURNAL, audit_id=2, journal_trade_id="journal-put"),
        ]
    )
    create_candidate_id = preview.rows[0].suggestion_id
    args = build_parser().parse_args(
        [
            "history-journal-repair-preview",
            "--action",
            "CREATE_CANDIDATE",
            "--underlying",
            "SPY",
            "--confidence",
            "HIGH",
        ]
    )

    displayed = checklist_module.filter_history_journal_suggestions(preview.rows, args)

    assert [row.suggestion_id for row in displayed] == [create_candidate_id]


def test_history_journal_repair_preview_suggestion_id_filters_to_one_row():
    preview = build_history_journal_suggestion_preview(
        [
            audit_row(MISSING_FROM_JOURNAL),
            audit_row(
                MATCHED_TO_JOURNAL,
                audit_id=2,
                history_open_order="open-b",
                history_close_order="close-b",
                journal_trade_id="journal-put",
            ),
        ]
    )
    wanted_id = preview.rows[1].suggestion_id
    args = build_parser().parse_args(
        ["history-journal-repair-preview", "--suggestion-id", wanted_id.replace("SUG-", "")]
    )

    displayed = checklist_module.filter_history_journal_suggestions(preview.rows, args)

    assert [row.suggestion_id for row in displayed] == [wanted_id]


def test_history_journal_repair_preview_default_is_compact(
    tmp_path,
    monkeypatch,
    capsys,
):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    monkeypatch.setattr(checklist_module, "console", Console(width=200))
    args = build_parser().parse_args(
        ["history-journal-repair-preview", "--action", "CREATE_CANDIDATE"]
    )

    checklist_module.history_journal_repair_preview(args)

    output = capsys.readouterr().out
    assert "short_next_step" in output
    assert "complete high-confidence historical lifecycle is missing from the journal" not in output
    assert "Review this candidate and retain its suggestion_id" not in output
    assert "No journal rows were changed." in output
    assert "No trade events were changed." in output
    assert "No repair actions were applied." in output


def test_history_journal_repair_preview_single_suggestion_shows_full_detail(
    tmp_path,
    monkeypatch,
    capsys,
):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    preview, _ = checklist_module.current_history_journal_suggestion_preview()
    suggestion_id = preview.rows[0].suggestion_id
    args = build_parser().parse_args(
        [
            "history-journal-repair-preview",
            "--suggestion-id",
            suggestion_id,
            "--debug",
        ]
    )

    checklist_module.history_journal_repair_preview(args)

    output = capsys.readouterr().out
    assert "History Journal Suggestion Detail" in output
    assert f"Suggestion ID: {suggestion_id}" in output
    assert "Reason: complete high-confidence historical lifecycle is missing from" in output
    assert "Suggested next step: Review this candidate and retain its suggestion_id" in output
    assert "History opening cashflow:" in output
    assert "History closing cashflow:" in output
    assert "Legs:" in output
    assert "Apply eligible: YES" in output


def test_create_candidate_preview_remains_read_only(
    tmp_path,
    monkeypatch,
    capsys,
):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    args = build_parser().parse_args(
        ["history-journal-repair-preview", "--action", "CREATE_CANDIDATE", "--debug"]
    )

    checklist_module.history_journal_repair_preview(args)

    assert journal_db.list_trades({"limit": 100}, db_path) == []
    assert journal_db.list_trade_events(path=db_path) == []
    output = capsys.readouterr().out
    assert "CREATE_CANDIDATE: 1" in output
    assert "No journal rows were changed." in output
    assert "No trade events were changed." in output
    assert "No repair actions were applied." in output


def test_history_journal_repair_preview_does_not_write_trades(tmp_path, monkeypatch):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)
    journal_db.upsert_trade(journal_trade(realised_pnl=10.0), db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    with journal_db.connect(db_path) as conn:
        before = conn.execute("SELECT * FROM trades ORDER BY trade_id").fetchall()

    args = build_parser().parse_args(["history-journal-repair-preview", "--debug"])
    checklist_module.history_journal_repair_preview(args)

    with journal_db.connect(db_path) as conn:
        after = conn.execute("SELECT * FROM trades ORDER BY trade_id").fetchall()
    assert [tuple(row) for row in after] == [tuple(row) for row in before]


def test_history_journal_repair_preview_does_not_write_trade_events(tmp_path, monkeypatch):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)
    journal_db.upsert_trade(journal_trade(), db_path)
    journal_db.add_trade_event(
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
        before = conn.execute("SELECT * FROM trade_events ORDER BY event_id").fetchall()

    args = build_parser().parse_args(["history-journal-repair-preview", "--debug"])
    checklist_module.history_journal_repair_preview(args)

    with journal_db.connect(db_path) as conn:
        after = conn.execute("SELECT * FROM trade_events ORDER BY event_id").fetchall()
    assert [tuple(row) for row in after] == [tuple(row) for row in before]


def test_history_journal_repair_preview_does_not_apply_repair_actions(
    tmp_path,
    monkeypatch,
    capsys,
):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    def unexpected_write(*args, **kwargs):
        raise AssertionError("read-only suggestion preview attempted a journal mutation")

    monkeypatch.setattr(journal_db, "upsert_trade", unexpected_write)
    monkeypatch.setattr(journal_db, "add_trade_event", unexpected_write)
    monkeypatch.setattr(journal_db, "update_trade_event_pnl", unexpected_write)

    args = build_parser().parse_args(["history-journal-repair-preview", "--debug"])
    checklist_module.history_journal_repair_preview(args)

    output = capsys.readouterr().out
    assert "No journal rows were changed." in output
    assert "No trade events were changed." in output
    assert "No repair actions were applied." in output
