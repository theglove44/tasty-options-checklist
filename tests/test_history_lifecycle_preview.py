from journal import db as journal_db
from journal.history_lifecycle_preview import (
    build_history_lifecycle_previews,
    group_normalized_history_fills,
)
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
    option_type="call",
    strike=500.0,
    side="BUY",
    open_close="OPEN",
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
        quantity=1.0,
        price=1.0,
        gross_value=gross_value,
        net_value=net_value,
        open_close=open_close,
        side=side,
        normalization_status=status,
        created_at="2026-06-15T12:00:00+00:00",
    )


def test_groups_fills_by_account_order_time_underlying_expiration():
    fills = [
        fill(1, order_id="order-1", option_type="put", strike=500, side="SELL"),
        fill(2, order_id="order-1", option_type="put", strike=495, side="BUY"),
        fill(3, order_id="order-2", option_type="call", strike=510, side="SELL"),
    ]

    groups = group_normalized_history_fills(fills)

    assert len(groups) == 2
    assert sorted(len(group) for group in groups.values()) == [1, 2]


def test_single_long_call_preview():
    previews = build_history_lifecycle_previews([fill(1, option_type="call", side="BUY", open_close="OPEN")])

    assert len(previews) == 1
    preview = previews[0]
    assert preview.strategy_preview == "single long call"
    assert preview.opened_or_closed == "OPEN"
    assert preview.confidence == "HIGH"


def test_put_credit_spread_preview():
    previews = build_history_lifecycle_previews(
        [
            fill(1, option_type="put", strike=500, side="SELL", gross_value=120, net_value=119),
            fill(2, option_type="put", strike=495, side="BUY", gross_value=-30, net_value=-31),
        ]
    )

    preview = previews[0]
    assert preview.strategy_preview == "put credit spread"
    assert preview.gross_cashflow == 90.0
    assert preview.net_cashflow == 88.0
    assert preview.confidence == "HIGH"


def test_call_credit_spread_preview():
    previews = build_history_lifecycle_previews(
        [
            fill(1, option_type="call", strike=505, side="SELL"),
            fill(2, option_type="call", strike=510, side="BUY"),
        ]
    )

    assert previews[0].strategy_preview == "call credit spread"
    assert previews[0].confidence == "HIGH"


def test_iron_condor_preview():
    previews = build_history_lifecycle_previews(
        [
            fill(1, option_type="put", strike=500, side="SELL"),
            fill(2, option_type="put", strike=495, side="BUY"),
            fill(3, option_type="call", strike=505, side="SELL"),
            fill(4, option_type="call", strike=510, side="BUY"),
        ]
    )

    assert previews[0].strategy_preview == "iron condor"
    assert previews[0].confidence == "HIGH"


def test_iron_fly_preview():
    previews = build_history_lifecycle_previews(
        [
            fill(1, option_type="put", strike=500, side="SELL"),
            fill(2, option_type="call", strike=500, side="SELL"),
            fill(3, option_type="put", strike=495, side="BUY"),
            fill(4, option_type="call", strike=505, side="BUY"),
        ]
    )

    assert previews[0].strategy_preview == "iron fly"
    assert previews[0].confidence == "HIGH"


def test_unknown_complex_preview_is_low_confidence():
    previews = build_history_lifecycle_previews(
        [
            fill(1, option_type="put", strike=500, side="SELL"),
            fill(2, option_type="call", strike=505, side="SELL"),
            fill(3, option_type="call", strike=510, side="BUY"),
        ]
    )

    assert previews[0].strategy_preview == "unknown complex"
    assert previews[0].confidence == "LOW"


def test_mixed_open_close_group_is_low_confidence():
    previews = build_history_lifecycle_previews(
        [
            fill(1, option_type="put", strike=500, side="SELL", open_close="OPEN"),
            fill(2, option_type="put", strike=495, side="BUY", open_close="CLOSE"),
        ]
    )

    assert previews[0].opened_or_closed == "MIXED"
    assert previews[0].confidence == "LOW"
    assert previews[0].reason == "mixed OPEN/CLOSE legs"


def test_unsupported_futures_option_rows_are_ignored():
    previews = build_history_lifecycle_previews(
        [
            fill(
                1,
                underlying="/ESU5",
                option_type="put",
                side="SELL",
                status="UNSUPPORTED_INSTRUMENT",
            )
        ]
    )

    assert previews == []


def test_non_trade_rows_are_ignored():
    previews = build_history_lifecycle_previews([fill(1, status="NON_TRADE")])

    assert previews == []


def test_history_lifecycles_preview_parser_accepts_flags():
    args = build_parser().parse_args(
        [
            "history-lifecycles-preview",
            "--underlying",
            "SPX",
            "--limit",
            "50",
            "--confidence",
            "LOW",
            "--debug",
        ]
    )

    assert args.command == "history-lifecycles-preview"
    assert args.underlying == "SPX"
    assert args.limit == 50
    assert args.confidence == "LOW"
    assert args.debug


def test_history_lifecycles_preview_command_does_not_write_trades_or_trade_events(tmp_path, monkeypatch):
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
    journal_db.upsert_normalized_history_fill(fill(1), db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    args = build_parser().parse_args(["history-lifecycles-preview", "--debug"])
    checklist_module.history_lifecycles_preview(args)

    with journal_db.connect(db_path) as conn:
        after = {
            "trades": conn.execute("SELECT COUNT(*) AS count FROM trades").fetchone()["count"],
            "events": conn.execute("SELECT COUNT(*) AS count FROM trade_events").fetchone()["count"],
        }
    assert after == before
