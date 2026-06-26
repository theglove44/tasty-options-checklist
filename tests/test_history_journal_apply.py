import json
import re
from types import SimpleNamespace

import pytest

from journal import db as journal_db
from journal.history_journal_repair_preview import (
    CREATE_CANDIDATE,
    IGNORE_LOW_CONFIDENCE,
    REVIEW_ADJUSTMENT,
    REVIEW_EXISTING,
    HistoryJournalSuggestion,
)
from journal.models import NormalizedHistoryFill
import tasty_checklist as checklist_module
from tasty_checklist import build_parser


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


def write_fills(db_path):
    journal_db.init_db(db_path)
    for item in lifecycle_fills():
        journal_db.upsert_normalized_history_fill(item, db_path)


def suggestion(*, action=CREATE_CANDIDATE, confidence="HIGH"):
    legs_json = json.dumps(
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
    return HistoryJournalSuggestion(
        suggestion_id="SUG-ABCDEF123456",
        action=action,
        confidence=confidence,
        account="acct-1",
        underlying="SPY",
        expiration="2025-03-21",
        strategy="put credit spread",
        history_open_time="2025-03-03T15:31:00+00:00",
        history_close_time="2025-03-04T15:31:00+00:00",
        history_open_order="open-put",
        history_close_order="close-put",
        history_audit_cashflow=56.0,
        journal_trade_id=None,
        journal_status="CLOSED",
        reason="test suggestion",
        suggested_next_step="test",
        audit_id=1,
        history_opening_cashflow=88.0,
        history_closing_cashflow=-32.0,
        history_legs_json=legs_json,
    )


def preview_for(row):
    return SimpleNamespace(rows=[row])


def first_suggestion_id(db_path, monkeypatch):
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    preview, _ = checklist_module.current_history_journal_suggestion_preview()
    return preview.rows[0].suggestion_id


def run_apply(db_path, monkeypatch, *args, suggestion_id=None):
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    selected_id = suggestion_id or first_suggestion_id(db_path, monkeypatch)
    parsed = build_parser().parse_args(["history-journal-apply", "--suggestion-id", selected_id, *args])
    checklist_module.history_journal_apply(parsed)


def test_dry_run_apply_creates_no_journal_row(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)

    run_apply(db_path, monkeypatch)

    assert journal_db.list_trades({"limit": 100}, db_path) == []
    output = capsys.readouterr().out
    assert "DRY RUN ONLY" in output
    assert "Duplicate check: PASS — no existing matching historical import found" in output
    assert "Official realised P/L: UNKNOWN" in output
    assert "history audit cashflow is not treated as" in output
    assert "official realised P/L in Stage 8." in output
    assert "No journal rows were changed." in output
    assert "No trade events were changed." in output


def test_confirm_creates_one_high_confidence_candidate(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)

    run_apply(db_path, monkeypatch, "--confirm")

    trades = journal_db.list_trades({"limit": 100}, db_path)
    assert len(trades) == 1
    assert journal_db.list_trade_events(path=db_path) == []
    output = capsys.readouterr().out
    assert "History Journal Apply — CONFIRMED" in output
    assert "Journal rows changed: 1" in output
    assert "Trade events changed: 0" in output


def test_missing_suggestion_id_is_rejected():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["history-journal-apply"])


def test_nonexistent_suggestion_id_is_rejected(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    args = build_parser().parse_args(
        ["history-journal-apply", "--suggestion-id", "SUG-FFFFFFFFFFFF", "--confirm"]
    )

    checklist_module.history_journal_apply(args)

    assert journal_db.list_trades({"limit": 100}, db_path) == []
    assert "does not exist" in capsys.readouterr().out


@pytest.mark.parametrize("action", [REVIEW_EXISTING, REVIEW_ADJUSTMENT, IGNORE_LOW_CONFIDENCE])
def test_refused_suggestion_actions_cannot_be_applied(
    action,
    tmp_path,
    monkeypatch,
    capsys,
):
    db_path = tmp_path / "history.sqlite3"
    journal_db.init_db(db_path)
    monkeypatch.setattr(
        checklist_module,
        "current_history_journal_suggestion_preview",
        lambda: (preview_for(suggestion(action=action)), []),
    )

    run_apply(db_path, monkeypatch, "--confirm")

    assert journal_db.list_trades({"limit": 100}, db_path) == []
    assert f"suggestion action {action} cannot be applied" in capsys.readouterr().out


def test_low_confidence_create_candidate_cannot_be_applied(
    tmp_path,
    monkeypatch,
    capsys,
):
    db_path = tmp_path / "history.sqlite3"
    journal_db.init_db(db_path)
    monkeypatch.setattr(
        checklist_module,
        "current_history_journal_suggestion_preview",
        lambda: (preview_for(suggestion(confidence="LOW")), []),
    )

    run_apply(db_path, monkeypatch, "--confirm")

    assert journal_db.list_trades({"limit": 100}, db_path) == []
    assert "suggestion confidence LOW cannot be applied" in capsys.readouterr().out


def test_duplicate_apply_is_refused(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)

    run_apply(db_path, monkeypatch, "--confirm")
    run_apply(db_path, monkeypatch, "--confirm")

    assert len(journal_db.list_trades({"limit": 100}, db_path)) == 1
    output = capsys.readouterr().out
    assert "Refused: matching historical import candidate already exists in journal." in output
    assert "Duplicate check: BLOCKED — matching historical import already exists" in output


def test_apply_can_find_stable_suggestion_id(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    preview, _ = checklist_module.current_history_journal_suggestion_preview()
    suggestion_id = preview.rows[0].suggestion_id

    run_apply(db_path, monkeypatch, suggestion_id=suggestion_id)

    assert re.fullmatch(r"SUG-[0-9A-F]{12}", suggestion_id)
    assert journal_db.list_trades({"limit": 100}, db_path) == []
    assert f"Suggestion: {suggestion_id}" in capsys.readouterr().out


def confirmed_trade(tmp_path, monkeypatch):
    db_path = tmp_path / "history.sqlite3"
    write_fills(db_path)
    run_apply(db_path, monkeypatch, "--confirm")
    return journal_db.list_trades({"limit": 100}, db_path)[0]


def test_created_trade_includes_history_import_note(tmp_path, monkeypatch):
    trade = confirmed_trade(tmp_path, monkeypatch)

    assert "Imported from tastytrade historical account history via guarded Stage 8 apply." in trade.notes
    assert re.search(r"history-journal-apply suggestion SUG-[0-9A-F]{12}", trade.notes)


def test_created_trade_preserves_legs(tmp_path, monkeypatch):
    trade = confirmed_trade(tmp_path, monkeypatch)

    legs = json.loads(trade.legs_json)
    assert {(leg["option_type"], leg["strike"], leg["quantity"]) for leg in legs} == {
        ("put", 495.0, 1.0),
        ("put", 500.0, -1.0),
    }


def test_created_trade_does_not_invent_realised_pnl(tmp_path, monkeypatch):
    trade = confirmed_trade(tmp_path, monkeypatch)

    assert trade.realised_pnl is None
    assert trade.realised_pnl_source == "UNKNOWN"
    assert trade.net_opening_cashflow == 88.0
    assert trade.net_closing_cashflow == -32.0


def test_history_journal_apply_parser_accepts_command():
    args = build_parser().parse_args(
        ["history-journal-apply", "--suggestion-id", "12"]
    )

    assert args.command == "history-journal-apply"


def test_history_journal_apply_parser_accepts_flags():
    args = build_parser().parse_args(
        [
            "history-journal-apply",
            "--suggestion-id",
            "SUG-ABCDEF123456",
            "--confirm",
            "--debug",
        ]
    )

    assert args.suggestion_id == "SUG-ABCDEF123456"
    assert args.confirm
    assert args.debug
