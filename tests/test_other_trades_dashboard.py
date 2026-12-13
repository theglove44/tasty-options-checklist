from argparse import Namespace
from dataclasses import replace
from datetime import date
import math

from journal.models import JournalTrade
from journal.models import AccountBalanceSnapshot
from journal import db as journal_db
from journal.stats import account_projection, close_month_performance, performance_block
import tasty_checklist as checklist_module
from tasty_checklist import (
    build_other_trades_calendar,
    build_parser,
    equivalent_history_trade_exists,
    import_other_history_trades_csv,
    other_history_trades_from_records,
    other_trades_monthly_activity,
    other_trades_monthly_net,
    render_other_trades_month_cards,
    other_trades_rows,
    render_other_trades_dashboard_html,
    show_other_trades_dashboard,
)
from tasty.history import stock_option_history_records_from_csv


def trade(
    symbol: str,
    pnl: float | None = 125.0,
    opened_at: str = "2026-06-03T14:00:00+00:00",
) -> JournalTrade:
    return JournalTrade(
        trade_id=f"trade-{symbol}-{opened_at}",
        opened_at=opened_at,
        closed_at=opened_at if pnl is not None else None,
        symbol=symbol,
        strategy_type="put-credit-spread",
        expiration="2026-07-17",
        dte_at_entry=44,
        quantity=1,
        strikes="500/495P",
        entry_credit=1.25,
        exit_debit=0.50 if pnl is not None else None,
        max_risk=375.0,
        realised_pnl=pnl,
        pnl_pct_of_max=(pnl / 375.0) if pnl is not None else None,
        winner=pnl is not None and pnl > 0,
        status="CLOSED" if pnl is not None else "OPEN",
        opening_side="CREDIT",
        premium_capture=(pnl / 125.0) if pnl is not None else None,
        realised_pnl_source="FILL_RECONCILED" if pnl is not None else "UNKNOWN",
    )


def history_record(symbol: str, action: str, price: float, timestamp: str, order_id: str) -> dict:
    return {
        "raw": {
            "symbol": symbol,
            "action": action,
            "quantity": 1,
            "price": price,
            "executed-at": timestamp,
            "ext-global-order-number": order_id,
            "underlying-symbol": "QQQ",
        }
    }


def symbol_history_record(
    underlying: str,
    symbol: str,
    action: str,
    price: float,
    timestamp: str,
    order_id: str,
) -> dict:
    record = history_record(symbol, action, price, timestamp, order_id)
    record["raw"]["underlying-symbol"] = underlying
    return record


def zero_dte_index_spread(symbol: str, pnl: float = 125.0) -> JournalTrade:
    """A same-day two-leg index spread, which belongs on the SPX/RUT 0DTE dashboard."""
    return replace(
        trade(symbol, pnl),
        trade_id=f"zero-dte-{symbol}",
        expiration="2026-06-03",
        dte_at_entry=0,
        legs_json='[{"strike": 500}, {"strike": 495}]',
    )


def test_other_dashboard_excludes_only_trades_shown_on_index_zero_dte_dashboard():
    rows = other_trades_rows(
        [
            trade("SPY"),
            zero_dte_index_spread("SPX"),
            zero_dte_index_spread("RUTW"),
            zero_dte_index_spread("XSP"),
            trade("SPXW"),
            replace(zero_dte_index_spread("SPX"), trade_id="spx-iron-condor", strategy_type="iron-condor"),
        ]
    )

    # XSP has no 0DTE dashboard, and multi-day or non-spread index trades are not on it either.
    assert sorted(row.trade_id for row in rows) == sorted(
        ["trade-SPY-2026-06-03T14:00:00+00:00", "zero-dte-XSP", "trade-SPXW-2026-06-03T14:00:00+00:00", "spx-iron-condor"]
    )


def test_other_dashboard_collapses_exact_close_duplicates_and_prefers_history_row():
    history = replace(
        trade("PLTR", 75.0, "2026-06-08T15:47:31+00:00"),
        trade_id="history-pltr",
        closed_at="2026-06-18T13:58:35+00:00",
        expiration="2026-07-17",
        strikes="150/155C",
        strategy_type="call-credit-spread",
        net_opening_cashflow=107.0,
        net_closing_cashflow=-32.0,
        premium_capture=0.7009,
        tags="[OTHER-TRADES] [HISTORY-BACKFILL]",
    )
    synced = replace(
        history,
        trade_id="synced-pltr",
        opened_at="2026-06-18",
        tags="",
        premium_capture=None,
    )

    rows = other_trades_rows([synced, history])
    rendered = render_other_trades_dashboard_html([synced, history], date(2026, 6, 1))

    assert rows == [history]
    assert equivalent_history_trade_exists(history, [synced]) is True
    assert "Exact Duplicates Excluded" in rendered
    assert "<strong>1</strong>" in rendered


def test_other_dashboard_keeps_repeat_trades_with_different_close_times():
    first = replace(trade("F", 72.0), closed_at="2026-05-14T13:41:22+00:00")
    second = replace(first, trade_id="second-f", closed_at="2026-05-14T13:42:22+00:00")

    rows = other_trades_rows([first, second])

    assert len(rows) == 2
    assert {row.trade_id for row in rows} == {first.trade_id, second.trade_id}


def test_other_dashboard_calendar_includes_non_zero_dte_trades():
    dashboard = build_other_trades_calendar([trade("SPY")], date(2026, 6, 1))

    assert dashboard.trade_count == 1
    assert dashboard.days[date(2026, 6, 3)].realised_pnl == 125.0


def test_other_dashboard_annual_view_has_one_net_figure_per_month():
    trades = [
        trade("SPY", 125.0),
        trade("QQQ", -75.0, "2026-07-08T14:00:00+00:00"),
        zero_dte_index_spread("SPX", 999.0),
        trade("AAPL", None, "2026-07-09T14:00:00+00:00"),
    ]

    monthly = other_trades_monthly_net(trades, 2026)
    rendered = render_other_trades_dashboard_html(trades, date(2026, 7, 1))

    assert len(monthly) == 12
    assert monthly[date(2026, 6, 1)] == 125.0
    assert monthly[date(2026, 7, 1)] == -75.0
    assert rendered.count('class="month-summary ') == 12
    assert "Close-month view" in rendered
    assert "2026 realised close-month net P/L" in rendered
    assert 'href="?month=2026-06&amp;view=calendar"' in rendered
    assert "+$125" in rendered
    assert "-$75" in rendered
    assert "<strong>$0</strong>" in rendered


def test_other_dashboard_close_month_totals_do_not_use_opening_month():
    closed_later = replace(
        trade("SPY", 125.0, "2026-01-03T14:00:00+00:00"),
        closed_at="2026-02-03T14:00:00+00:00",
    )

    monthly = other_trades_monthly_net([closed_later], 2026)

    assert monthly[date(2026, 1, 1)] == 0.0
    assert monthly[date(2026, 2, 1)] == 125.0


def test_other_dashboard_month_cards_show_ytd_and_opened_closed_counts():
    trades = [
        replace(trade("SPY", 100.0, "2026-01-05T14:00:00+00:00"), closed_at="2026-02-03T14:00:00+00:00"),
        trade("QQQ", -40.0, "2026-02-10T14:00:00+00:00"),
        trade("IWM", None, "2026-02-12T14:00:00+00:00"),
        trade("DIA", 25.0, "2026-04-02T14:00:00+00:00"),
    ]

    activity = other_trades_monthly_activity(trades, 2026)
    cards = render_other_trades_month_cards(trades, 2026, date(2026, 4, 20))

    assert activity[date(2026, 1, 1)] == (1, 0)
    assert activity[date(2026, 2, 1)] == (2, 2)
    assert activity[date(2026, 4, 1)] == (1, 1)
    assert "1 opened · 0 closed" in cards
    assert "2 opened · 2 closed" in cards
    assert 'YTD <b class="profit">+$60</b>' in cards
    assert 'YTD <b class="profit">+$85</b>' in cards
    assert cards.count("<em>YTD —</em>") == 8


def test_other_dashboard_renders_history_and_backfilled_metrics():
    rendered = render_other_trades_dashboard_html([trade("SPY")], date(2026, 6, 1))

    assert "All Other Trades" in rendered
    assert "except SPX/RUT 0DTE spreads" in rendered
    assert "Win Rate" in rendered
    assert "Avg Premium Capture" in rendered
    assert 'id="perf-data"' not in rendered
    assert "SPY" in rendered
    assert "44 DTE" in rendered
    assert "Fill Reconciled" in rendered
    assert '<meta http-equiv="refresh"' not in rendered
    assert "window.setTimeout(()=>window.location.reload(),30000)" in rendered
    assert "url.searchParams.set('symbol',symbol.value)" in rendered
    assert "url.searchParams.set('strategy',strategy.value)" in rendered
    assert "requestedSymbol=params.get('symbol')" in rendered
    assert "requestedStrategy=params.get('strategy')" in rendered


def test_performance_uses_close_dates_known_pnl_and_capital_coverage():
    trades = [
        replace(trade("SPY", 100.0), closed_at="2026-01-03T14:00:00+00:00"),
        replace(trade("QQQ", 0.0), closed_at="2026-02-03T14:00:00+00:00"),
        replace(trade("AAPL", -50.0), closed_at="2026-02-04T14:00:00+00:00", max_risk=None),
        replace(trade("MSFT", None), status="CLOSED", closed_at="2026-02-05T14:00:00+00:00"),
        replace(trade("NVDA", -25.0), closed_at=None),
        replace(trade("TSLA", None), status="ADJUSTED", max_risk=90.0),
        replace(trade("META", None), status="OPEN", tags="[POSSIBLE-ADJUSTMENT]", max_risk=999.0),
    ]

    block = performance_block(trades)
    months = close_month_performance(trades, 2026)

    assert block.known_closed == 4
    assert block.total_closed == 5
    assert block.net_pnl == 25.0
    assert block.win_rate == 0.25
    assert block.profit_factor == 100 / 75
    assert block.capital_covered == 3
    assert block.open_lifecycles == 1
    assert block.known_open_risk == 90.0
    assert block.max_drawdown == -75.0
    assert block.losing_streak == 2
    assert months[date(2026, 1, 1)].net_pnl == 100.0
    assert months[date(2026, 2, 1)].net_pnl == -50.0


def test_projection_includes_gaps_excludes_current_month_and_requires_snapshot():
    trades = [
        replace(trade("SPY", 100.0), closed_at="2026-01-10T14:00:00+00:00"),
        replace(trade("QQQ", 50.0), closed_at="2026-03-10T14:00:00+00:00"),
        replace(trade("AAPL", 999.0), closed_at="2026-04-02T14:00:00+00:00"),
    ]

    unavailable = account_projection(trades, None, date(2026, 4, 15))
    projection = account_projection(trades, 1_000.0, date(2026, 4, 15))

    assert unavailable.available is False
    assert projection.available is True
    assert projection.lookback_months == 3
    assert projection.known_pnl == 150.0
    assert projection.monthly_run_rate == 50.0
    assert projection.horizon_12 == 1_600.0


def test_projection_rejects_all_unknown_or_insufficient_pnl_coverage():
    unknown = [
        replace(trade("SPY", None), status="CLOSED", closed_at="2026-01-10T14:00:00+00:00"),
        replace(trade("QQQ", None), status="EXPIRED", closed_at="2026-02-10T14:00:00+00:00"),
        replace(trade("AAPL", None), status="CLOSED", closed_at="2026-03-10T14:00:00+00:00"),
    ]
    sparse = unknown[:-1] + [replace(trade("MSFT", 10.0), closed_at="2026-03-10T14:00:00+00:00")]

    all_unknown = account_projection(unknown, 1_000.0, date(2026, 4, 15))
    insufficient = account_projection(sparse, 1_000.0, date(2026, 4, 15))

    assert all_unknown.available is False
    assert all_unknown.known_closed == 0
    assert all_unknown.window_start == date(2026, 1, 1)
    assert "No known realised P/L" in all_unknown.reason
    assert insufficient.available is False
    assert insufficient.known_closed == 1
    assert insufficient.total_closed == 3
    assert "below 50%" in insufficient.reason


def test_calendar_and_close_month_exclude_open_lifecycle_partial_pnl():
    partial_rows = [
        replace(trade("OPEN", 80.0), status="OPEN", closed_at="2026-06-03T14:00:00+00:00"),
        replace(trade("ADJUSTED", 70.0), status="ADJUSTED", closed_at="2026-06-03T14:00:00+00:00"),
        replace(trade("REVIEW", 60.0), status="REVIEW", closed_at="2026-06-03T14:00:00+00:00"),
        replace(trade("MARKER", 50.0), status="OPEN", tags="[POSSIBLE-ADJUSTMENT]", closed_at="2026-06-03T14:00:00+00:00"),
        replace(trade("CLOSED", 40.0), status="CLOSED", closed_at="2026-06-03T14:00:00+00:00"),
    ]

    calendar = build_other_trades_calendar(partial_rows, date(2026, 6, 1))
    monthly = other_trades_monthly_net(partial_rows, 2026)

    assert calendar.days[date(2026, 6, 3)].realised_pnl == 40.0
    assert monthly[date(2026, 6, 1)] == 40.0


def test_performance_uses_intraday_close_order_and_explicit_profit_factor_edges():
    intraday = [
        replace(trade("LOSS-AM", -50.0), trade_id="z-loss-am", closed_at="2026-02-01T09:00:00+00:00"),
        replace(trade("WIN-PM", 100.0), trade_id="a-win-pm", closed_at="2026-02-01T15:00:00+00:00"),
        replace(trade("LOSS-NEXT", -75.0), trade_id="a-loss-next", closed_at="2026-02-02T09:00:00+00:00"),
    ]
    all_wins = performance_block([replace(trade("W1", 10.0)), replace(trade("W2", 20.0))])
    all_losses = performance_block([replace(trade("L1", -10.0)), replace(trade("L2", -20.0))])
    breakeven = performance_block([replace(trade("B", 0.0))])
    empty = performance_block([])

    assert performance_block(intraday).max_drawdown == -75.0
    assert math.isinf(all_wins.profit_factor)
    assert all_losses.profit_factor == 0.0
    assert breakeven.profit_factor is None
    assert empty.profit_factor is None
    assert checklist_module.format_profit_factor(all_wins.profit_factor) == "∞ (no gross loss)"


def test_balance_snapshot_is_account_scoped_and_keeps_freshest_capture(tmp_path):
    path = tmp_path / "journal.sqlite3"
    journal_db.upsert_account_balance_snapshot(AccountBalanceSnapshot("A", "2026-01-01", 1000.0, "2026-01-01T10:00:00+00:00"), path)
    journal_db.upsert_account_balance_snapshot(AccountBalanceSnapshot("A", "2026-01-01", 900.0, "2026-01-01T09:00:00+00:00"), path)
    journal_db.upsert_account_balance_snapshot(AccountBalanceSnapshot("B", "2026-01-01", 2000.0, "2026-01-01T11:00:00+00:00"), path)

    assert journal_db.latest_account_balance_snapshot("A", path).net_liquidating_value == 1000.0
    assert journal_db.latest_account_balance_snapshot("B", path).net_liquidating_value == 2000.0


def test_other_history_backfill_reconstructs_non_index_spread_metrics():
    records = [
        history_record("QQQ   260717P00500000", "Sell to Open", 2.00, "2026-06-03T14:00:00+00:00", "open-1"),
        history_record("QQQ   260717P00495000", "Buy to Open", 1.00, "2026-06-03T14:00:00+00:00", "open-1"),
        history_record("QQQ   260717P00500000", "Buy to Close", 0.70, "2026-06-05T14:00:00+00:00", "close-1"),
        history_record("QQQ   260717P00495000", "Sell to Close", 0.30, "2026-06-05T14:00:00+00:00", "close-1"),
    ]

    trades, skipped = other_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    result = trades[0]
    assert result.symbol == "QQQ"
    assert result.dte_at_entry == 44
    assert result.entry_credit == 1.0
    assert result.max_risk == 400.0
    assert result.realised_pnl == 60.0
    assert result.pnl_pct_of_max == 0.15
    assert result.premium_capture == 0.6
    assert result.realised_pnl_source == "FILL_RECONCILED"


def test_other_history_backfill_combines_split_order_iron_condor_lifecycle():
    records = [
        history_record("QQQ   260717C00550000", "Sell to Open", 1.29, "2026-06-02T17:04:28+00:00", "open-call"),
        history_record("QQQ   260717C00552000", "Buy to Open", 0.94, "2026-06-02T17:04:28+00:00", "open-call"),
        history_record("QQQ   260717P00500000", "Sell to Open", 0.92, "2026-06-02T17:04:39+00:00", "open-put"),
        history_record("QQQ   260717P00498000", "Buy to Open", 0.67, "2026-06-02T17:04:39+00:00", "open-put"),
        history_record("QQQ   260717C00550000", "Buy to Close", 1.85, "2026-06-26T15:56:29+00:00", "close-call"),
        history_record("QQQ   260717C00552000", "Sell to Close", 1.25, "2026-06-26T15:56:29+00:00", "close-call"),
        history_record("QQQ   260717P00500000", "Buy to Close", 0.19, "2026-06-26T15:58:42+00:00", "close-put"),
        history_record("QQQ   260717P00498000", "Sell to Close", 0.15, "2026-06-26T15:58:42+00:00", "close-put"),
    ]

    trades, skipped = other_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    result = trades[0]
    assert result.strategy_type == "iron-condor"
    assert result.strikes == "500/498P 550/552C"
    assert result.entry_credit == 0.60
    assert result.exit_debit == 0.64
    assert result.max_risk == 140.0
    assert result.realised_pnl == -4.0
    assert result.closed_at == "2026-06-26T15:58:42+00:00"
    assert "open-call+open-put" in result.notes
    assert "close-call+close-put" in result.notes


def test_other_history_backfill_keeps_rolled_iron_condor_as_one_lifecycle():
    record = lambda symbol, action, price, timestamp, order: symbol_history_record(
        "NFLX", symbol, action, price, timestamp, order
    )
    records = [
        record("NFLX  260918C00081000", "Sell to Open", 1.45, "2026-08-04T14:35:33+00:00", "open"),
        record("NFLX  260918C00084000", "Buy to Open", 0.94, "2026-08-04T14:35:33+00:00", "open"),
        record("NFLX  260918P00063000", "Buy to Open", 0.47, "2026-08-04T14:35:33+00:00", "open"),
        record("NFLX  260918P00066000", "Sell to Open", 0.89, "2026-08-04T14:35:33+00:00", "open"),
        record("NFLX  260918C00081000", "Buy to Close", 2.81, "2026-08-19T14:09:12+00:00", "roll-call"),
        record("NFLX  260918C00084000", "Sell to Close", 1.68, "2026-08-19T14:09:12+00:00", "roll-call"),
        record("NFLX  260918C00085000", "Sell to Open", 1.41, "2026-08-19T14:09:12+00:00", "roll-call"),
        record("NFLX  260918C00088000", "Buy to Open", 0.79, "2026-08-19T14:09:12+00:00", "roll-call"),
        record("NFLX  260918P00063000", "Sell to Close", 0.07, "2026-08-19T14:10:00+00:00", "roll-put"),
        record("NFLX  260918P00066000", "Buy to Close", 0.11, "2026-08-19T14:10:00+00:00", "roll-put"),
        record("NFLX  260918P00073000", "Buy to Open", 0.56, "2026-08-19T14:10:00+00:00", "roll-put"),
        record("NFLX  260918P00076000", "Sell to Open", 1.20, "2026-08-19T14:10:00+00:00", "roll-put"),
        record("NFLX  260918C00085000", "Buy to Close", 0.94, "2026-08-28T13:54:22+00:00", "close"),
        record("NFLX  260918C00088000", "Sell to Close", 0.44, "2026-08-28T13:54:22+00:00", "close"),
        record("NFLX  260918P00073000", "Sell to Close", 0.22, "2026-08-28T13:54:22+00:00", "close"),
        record("NFLX  260918P00076000", "Buy to Close", 0.56, "2026-08-28T13:54:22+00:00", "close"),
    ]

    imported, skipped = other_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(imported) == 1
    lifecycle = imported[0]
    assert lifecycle.opened_at == "2026-08-04T14:35:33+00:00"
    assert lifecycle.closed_at == "2026-08-28T13:54:22+00:00"
    assert lifecycle.strategy_type == "iron-condor"
    assert lifecycle.realised_pnl == 18.0
    assert "[MULTI-ORDER-LIFECYCLE]" in lifecycle.tags

    original_component = replace(
        lifecycle,
        trade_id="old-original",
        opened_at="2026-08-19",
        closed_at="2026-08-19T14:10:00+00:00",
        realised_pnl=-24.0,
        tags="",
        notes="",
        legs_json=checklist_module.legs_payload(checklist_module.parse_journal_legs(lifecycle)[:4]),
    )
    replacement_component = replace(
        lifecycle,
        trade_id="old-replacement",
        opened_at="2026-08-22",
        realised_pnl=42.0,
        tags="",
        notes="",
        legs_json=checklist_module.legs_payload(checklist_module.parse_journal_legs(lifecycle)[4:]),
    )
    assert other_trades_rows([original_component, replacement_component, lifecycle]) == [lifecycle]

    mismatched_component = replace(original_component, realised_pnl=-25.0)
    unverified_rows = other_trades_rows([mismatched_component, replacement_component, lifecycle])
    assert {row.trade_id for row in unverified_rows} == {"old-original", "old-replacement"}


def test_other_history_backfill_keeps_cross_expiration_calendar_as_one_lifecycle():
    record = lambda symbol, action, price, timestamp, order: symbol_history_record(
        "EBAY", symbol, action, price, timestamp, order
    )
    records = [
        record("EBAY  260918P00105000", "Sell to Open", 3.37, "2026-08-10T14:58:10+00:00", "open"),
        record("EBAY  261016P00105000", "Buy to Open", 4.68, "2026-08-10T14:58:10+00:00", "open"),
        record("EBAY  260918P00105000", "Buy to Close", 2.39, "2026-09-01T15:27:25+00:00", "close"),
        record("EBAY  261016P00105000", "Sell to Close", 3.83, "2026-09-01T15:27:25+00:00", "close"),
    ]

    imported, skipped = other_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(imported) == 1
    lifecycle = imported[0]
    assert lifecycle.strategy_type == "put-calendar"
    assert lifecycle.strikes == "105P 18 Sep → 16 Oct"
    assert lifecycle.entry_debit == 1.31
    assert lifecycle.max_risk == 131.0
    assert lifecycle.realised_pnl == 13.0
    assert lifecycle.closed_at == "2026-09-01T15:27:25+00:00"

    first_leg, second_leg = checklist_module.parse_journal_legs(lifecycle)
    components = [
        replace(
            lifecycle,
            trade_id="old-short",
            opened_at="2026-08-29",
            strategy_type="short-put",
            strikes="105P",
            realised_pnl=98.0,
            tags="",
            notes="",
            legs_json=checklist_module.legs_payload([first_leg]),
        ),
        replace(
            lifecycle,
            trade_id="old-long",
            opened_at="2026-08-29",
            strategy_type="long-put",
            strikes="105P",
            realised_pnl=-85.0,
            tags="",
            notes="",
            legs_json=checklist_module.legs_payload([second_leg]),
        ),
    ]
    assert other_trades_rows([*components, lifecycle]) == [lifecycle]
    # With no standalone rows to replace, the lifecycle is the only record and must still show.
    assert other_trades_rows([lifecycle]) == [lifecycle]


def test_other_history_backfill_imports_cash_settled_xsp_spread_before_fees():
    record = lambda symbol, action, price, order: symbol_history_record(
        "XSP", symbol, action, price, "2026-06-03T14:00:00+00:00", order
    )
    settlement = lambda symbol, subtype, value, net_value, record_id: {
        "raw": {
            "id": record_id,
            "symbol": symbol,
            "quantity": 1,
            "value": value,
            "net-value": net_value,
            "executed-at": "2026-06-03T21:00:00+00:00",
            "transaction-sub-type": subtype,
            "description": f"{subtype} of {symbol}",
            "underlying-symbol": "XSP",
        }
    }
    records = [
        record("XSP   260603C00600000", "Sell to Open", 2.00, "open"),
        record("XSP   260603C00601000", "Buy to Open", 1.50, "open"),
        settlement("XSP   260603C00600000", "Cash Settled Assignment", -60.0, -65.0, "assigned"),
        settlement("XSP   260603C00601000", "Expiration", 0.0, 0.0, "expired"),
    ]

    trades, skipped = other_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    assert trades[0].symbol == "XSP"
    assert trades[0].strategy_type == "call-credit-spread"
    assert trades[0].realised_pnl_source == "CASH_SETTLED"
    assert trades[0].realised_pnl == -10.0


def xsp_expiry_settlement_records():
    record = lambda symbol, action, price, order: symbol_history_record(
        "XSP", symbol, action, price, "2026-12-07T15:50:48+00:00", order
    )
    settlement = lambda symbol, subtype, value, record_id: {
        "raw": {
            "id": record_id,
            "symbol": symbol,
            "quantity": 1,
            "value": value,
            "executed-at": "2026-12-07T22:00:00+00:00",
            "transaction-sub-type": subtype,
            "description": f"{subtype} of {symbol}",
            "underlying-symbol": "XSP",
        }
    }
    return [
        record("XSP   261207C00722000", "Sell to Open", 2.29, "open"),
        record("XSP   261207C00723000", "Buy to Open", 1.73, "open"),
        settlement("XSP   261207C00723000", "Expiration", 0.0, "expired"),
        settlement("XSP   261207C00722000", "Cash Settled Assignment", -25.0, "assigned"),
    ]


def xsp_unknown_close_live_row(pnl, closed_at="2026-12-10T13:41:49+00:00"):
    return replace(
        trade("XSP", pnl=None),
        trade_id="acct-XSP-call-credit-spread-2026-12-07-722-723C-1",
        opened_at="2026-12-07",
        closed_at=closed_at,
        expiration="2026-12-07",
        dte_at_entry=0,
        strikes="722/723C",
        strategy_type="call-credit-spread",
        entry_credit=0.56,
        exit_debit=None,
        max_risk=44.0,
        realised_pnl=pnl,
        pnl_pct_of_max=None,
        winner=None,
        status="CLOSED",
        premium_capture=None,
        realised_pnl_source="UNKNOWN" if pnl is None else "FILL_RECONCILED",
        source_account="acct",
        notes="closed position disappeared; closing fill not found",
        tags="",
    )


def test_other_history_backfill_supersedes_unknown_close_live_row():
    live_row = xsp_unknown_close_live_row(pnl=None)

    trades, skipped = other_history_trades_from_records(xsp_expiry_settlement_records(), "acct", [live_row])

    assert skipped == 0
    assert len(trades) == 1
    result = trades[0]
    # The verified history close overwrites the live-synced row in place, keeping its identity.
    assert result.trade_id == live_row.trade_id
    assert result.opened_at == "2026-12-07"
    assert result.realised_pnl == 31.0
    assert result.realised_pnl_source == "CASH_SETTLED"
    assert result.closed_at == "2026-12-07T22:00:00+00:00"
    assert result.status == "CLOSED"
    assert "closing fill not found" in result.notes
    assert "history backfill" in result.notes
    assert "[HISTORY-BACKFILL]" in result.tags


def test_other_history_backfill_still_skips_duplicate_with_known_close():
    live_row = xsp_unknown_close_live_row(pnl=31.0, closed_at="2026-12-07T22:00:00+00:00")

    trades, skipped = other_history_trades_from_records(xsp_expiry_settlement_records(), "acct", [live_row])

    assert trades == []
    assert skipped == 1


def test_other_history_backfill_imports_broken_wing_butterfly_with_split_fills():
    record = lambda symbol, action, price, timestamp, order: symbol_history_record(
        "SPY", symbol, action, price, timestamp, order
    )
    records = [
        record("SPY   250605P00597000", "Buy to Open", 3.00, "2025-06-04T14:34:45+00:00", "open"),
        # The two short middle contracts can fill separately within the same order.
        record("SPY   250605P00596000", "Sell to Open", 2.60, "2025-06-04T14:34:45+00:00", "open"),
        record("SPY   250605P00596000", "Sell to Open", 2.60, "2025-06-04T14:34:45+00:00", "open"),
        record("SPY   250605P00593000", "Buy to Open", 1.81, "2025-06-04T14:34:45+00:00", "open"),
        record("SPY   250605P00597000", "Sell to Close", 1.20, "2025-06-05T15:44:23+00:00", "close"),
        record("SPY   250605P00596000", "Buy to Close", 0.80, "2025-06-05T15:44:23+00:00", "close"),
        record("SPY   250605P00596000", "Buy to Close", 0.80, "2025-06-05T15:44:23+00:00", "close"),
        record("SPY   250605P00593000", "Sell to Close", 0.10, "2025-06-05T15:44:23+00:00", "close"),
    ]

    trades, skipped = other_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    butterfly = trades[0]
    assert butterfly.strategy_type == "put-broken-wing-butterfly"
    assert butterfly.strikes == "597/596/593P"
    # Opened for a $39 credit: worst case below 593 is 2 x $100 - $39, best case at 596 is $100 + $39.
    assert butterfly.net_opening_cashflow == 39.0
    assert butterfly.max_risk == 161.0
    assert butterfly.max_profit == 139.0
    assert butterfly.realised_pnl == 39.0 + (120.0 - 160.0 + 10.0)


def test_other_history_backfill_imports_symmetric_long_call_butterfly():
    record = lambda symbol, action, price, timestamp, order: symbol_history_record(
        "AMD", symbol, action, price, timestamp, order
    )
    records = [
        record("AMD   260805C00552500", "Buy to Open", 12.00, "2026-08-04T16:18:21+00:00", "open"),
        record("AMD   260805C00562500", "Sell to Open", 6.50, "2026-08-04T16:18:21+00:00", "open"),
        record("AMD   260805C00562500", "Sell to Open", 6.50, "2026-08-04T16:18:21+00:00", "open"),
        record("AMD   260805C00572500", "Buy to Open", 2.60, "2026-08-04T16:18:21+00:00", "open"),
        record("AMD   260805C00552500", "Sell to Close", 11.00, "2026-08-05T19:34:06+00:00", "close"),
        record("AMD   260805C00562500", "Buy to Close", 5.00, "2026-08-05T19:34:06+00:00", "close"),
        record("AMD   260805C00562500", "Buy to Close", 5.00, "2026-08-05T19:34:06+00:00", "close"),
        record("AMD   260805C00572500", "Sell to Close", 0.50, "2026-08-05T19:34:06+00:00", "close"),
    ]

    trades, _ = other_history_trades_from_records(records, "acct", [])

    assert [trade.strategy_type for trade in trades] == ["long-call-butterfly"]
    assert trades[0].max_risk == 160.0
    assert trades[0].max_profit == 840.0
    assert trades[0].realised_pnl == -160.0 + 150.0


def staged_put_butterfly_records() -> list[dict]:
    """A 100/95 put credit spread, later turned into a 105/100/95 put butterfly by a second order."""
    record = lambda symbol, action, price, timestamp, order: symbol_history_record(
        "QQQ", symbol, action, price, timestamp, order
    )
    return [
        record("QQQ   260717P00100000", "Sell to Open", 2.00, "2026-07-01T14:00:00+00:00", "spread"),
        record("QQQ   260717P00095000", "Buy to Open", 0.80, "2026-07-01T14:00:00+00:00", "spread"),
        record("QQQ   260717P00105000", "Buy to Open", 4.00, "2026-07-03T15:00:00+00:00", "adjust"),
        record("QQQ   260717P00100000", "Sell to Open", 1.70, "2026-07-03T15:00:00+00:00", "adjust"),
    ]


def test_other_history_backfill_joins_butterfly_built_over_two_orders():
    record = lambda symbol, action, price: symbol_history_record(
        "QQQ", symbol, action, price, "2026-07-10T16:00:00+00:00", "close"
    )
    records = [
        *staged_put_butterfly_records(),
        record("QQQ   260717P00105000", "Sell to Close", 5.10),
        record("QQQ   260717P00100000", "Buy to Close", 1.20),
        record("QQQ   260717P00100000", "Buy to Close", 1.20),
        record("QQQ   260717P00095000", "Sell to Close", 0.10),
    ]

    trades, skipped = other_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    butterfly = trades[0]
    assert butterfly.strategy_type == "long-put-butterfly"
    assert butterfly.strikes == "105/100/95P"
    assert butterfly.opened_at == "2026-07-01T14:00:00+00:00"
    assert "spread+adjust" in butterfly.notes
    # Opening cash from both orders: +120 (spread credit) then -230 (adjustment debit).
    assert butterfly.net_opening_cashflow == -110.0
    assert butterfly.realised_pnl == -110.0 + (510.0 - 240.0 + 10.0)
    assert butterfly.max_risk == 110.0
    assert butterfly.max_profit == 390.0


def test_other_history_backfill_closes_staged_butterfly_at_expiration():
    expired = lambda symbol, record_id: {
        "raw": {
            "id": record_id,
            "symbol": symbol,
            "quantity": 2 if "00100000" in symbol else 1,
            "value": 0.0,
            "net-value": 0.0,
            "executed-at": "2026-07-17T21:00:00+00:00",
            "transaction-sub-type": "Expiration",
            "description": f"Removal of {symbol} due to expiration",
            "underlying-symbol": "QQQ",
        }
    }
    records = [
        *staged_put_butterfly_records(),
        expired("QQQ   260717P00105000", "x105"),
        expired("QQQ   260717P00100000", "x100"),
        expired("QQQ   260717P00095000", "x95"),
    ]

    trades, _ = other_history_trades_from_records(records, "acct", [])

    assert [trade.strategy_type for trade in trades] == ["long-put-butterfly"]
    assert trades[0].realised_pnl == -110.0
    assert trades[0].realised_pnl_source == "EXPIRED"


def test_other_history_backfill_keeps_spreads_separate_when_first_closed_before_second_opened():
    record = lambda symbol, action, price, timestamp, order: symbol_history_record(
        "QQQ", symbol, action, price, timestamp, order
    )
    records = [
        *staged_put_butterfly_records()[:2],
        record("QQQ   260717P00100000", "Buy to Close", 1.00, "2026-07-02T15:00:00+00:00", "early-close"),
        record("QQQ   260717P00095000", "Sell to Close", 0.30, "2026-07-02T15:00:00+00:00", "early-close"),
        *staged_put_butterfly_records()[2:],
        record("QQQ   260717P00105000", "Sell to Close", 5.10, "2026-07-10T16:00:00+00:00", "close"),
        record("QQQ   260717P00100000", "Buy to Close", 1.20, "2026-07-10T16:00:00+00:00", "close"),
    ]

    trades, _ = other_history_trades_from_records(records, "acct", [])

    # The credit spread closed on its own, so the later debit spread stays a separate trade, not a butterfly.
    assert [(trade.strategy_type, trade.strikes, trade.realised_pnl) for trade in trades] == [
        ("put-credit-spread", "100/95P", 50.0),
        ("put-debit-spread", "105/100P", 160.0),
    ]


def test_other_history_backfill_imports_call_debit_spread_with_debit_risk():
    record = lambda symbol, action, price, timestamp, order: symbol_history_record(
        "META", symbol, action, price, timestamp, order
    )
    records = [
        record("META  261120C00707500", "Buy to Open", 12.40, "2026-10-28T14:30:00+00:00", "open"),
        record("META  261120C00710000", "Sell to Open", 11.30, "2026-10-28T14:30:00+00:00", "open"),
        record("META  261120C00707500", "Sell to Close", 15.00, "2026-10-30T15:00:00+00:00", "close"),
        record("META  261120C00710000", "Buy to Close", 13.20, "2026-10-30T15:00:00+00:00", "close"),
    ]

    trades, skipped = other_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    spread = trades[0]
    assert spread.strategy_type == "call-debit-spread"
    assert spread.strikes == "707.5/710C"
    assert spread.opening_side == "DEBIT"
    assert spread.entry_debit == 1.1
    # Risk is the $110 debit paid, not the $250 width; best case is width minus debit.
    assert spread.max_risk == 110.0
    assert spread.max_profit == 140.0
    assert spread.realised_pnl == -110.0 + 180.0


def test_other_history_backfill_treats_synced_unknown_complex_row_as_same_debit_spread():
    record = lambda symbol, action, price, timestamp, order: symbol_history_record(
        "META", symbol, action, price, timestamp, order
    )
    records = [
        record("META  261120C00707500", "Buy to Open", 12.40, "2026-10-28T14:30:00+00:00", "open"),
        record("META  261120C00710000", "Sell to Open", 11.30, "2026-10-28T14:30:00+00:00", "open"),
        record("META  261120C00707500", "Sell to Close", 15.00, "2026-10-30T15:00:00+00:00", "close"),
        record("META  261120C00710000", "Buy to Close", 13.20, "2026-10-30T15:00:00+00:00", "close"),
    ]
    imported, _ = other_history_trades_from_records(records, "acct", [])
    # Live sync saw the open spread first and could only record it as unknown-complex.
    synced = replace(imported[0], trade_id="synced-meta", strategy_type="unknown-complex", tags="[REVIEW]")

    trades, skipped = other_history_trades_from_records(records, "acct", [synced])

    assert trades == []
    assert skipped == 1


def spx_record(symbol: str, action: str, price: float, timestamp: str, order: str) -> dict:
    return symbol_history_record("SPX", symbol, action, price, timestamp, order)


def spx_settlement(symbol: str, subtype: str, value: float, timestamp: str, record_id: str) -> dict:
    return {
        "raw": {
            "id": record_id,
            "symbol": symbol,
            "quantity": 1,
            "value": value,
            "net-value": value - 5.0 if subtype.startswith("Cash") else value,
            "executed-at": timestamp,
            "transaction-sub-type": subtype,
            "description": f"{subtype} of {symbol}",
            "underlying-symbol": "SPX",
        }
    }


def test_other_history_backfill_imports_multi_day_spx_spread_settled_in_cash():
    records = [
        spx_record("SPXW  260619P07400000", "Sell to Open", 6.00, "2026-06-12T14:30:00+00:00", "open"),
        spx_record("SPXW  260619P07395000", "Buy to Open", 4.50, "2026-06-12T14:30:00+00:00", "open"),
        spx_settlement("SPXW  260619P07400000", "Cash Settled Assignment", -300.0, "2026-06-19T21:00:00+00:00", "assigned"),
        spx_settlement("SPXW  260619P07395000", "Expiration", 0.0, "2026-06-19T21:00:00+00:00", "expired"),
    ]

    trades, skipped = other_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    spread = trades[0]
    assert (spread.symbol, spread.strategy_type, spread.strikes, spread.dte_at_entry) == ("SPX", "put-credit-spread", "7400/7395P", 7)
    assert spread.realised_pnl_source == "CASH_SETTLED"
    assert spread.realised_pnl == 150.0 - 300.0
    assert spread.max_risk == 350.0


def test_other_history_backfill_leaves_same_day_spx_spreads_to_index_importer():
    records = [
        spx_record("SPXW  260612P07400000", "Sell to Open", 2.00, "2026-06-12T14:30:00+00:00", "open"),
        spx_record("SPXW  260612P07395000", "Buy to Open", 1.00, "2026-06-12T14:30:00+00:00", "open"),
        spx_record("SPXW  260612P07400000", "Buy to Close", 0.50, "2026-06-12T16:00:00+00:00", "close"),
        spx_record("SPXW  260612P07395000", "Sell to Close", 0.20, "2026-06-12T16:00:00+00:00", "close"),
    ]

    trades, _ = other_history_trades_from_records(records, "acct", [])

    assert trades == []


def test_stock_option_csv_filters_indexes_futures_and_non_trade_rows(tmp_path):
    csv_path = tmp_path / "transactions.csv"
    csv_path.write_text(
        "Date,Type,Sub Type,Action,Symbol,Instrument Type,Description,Value,Quantity,Average Price,Commissions,Fees,Multiplier,Root Symbol,Underlying Symbol,Expiration Date,Strike Price,Call or Put,Order #,Total,Currency\n"
        "2025-06-03T14:00:00+0000,Trade,Sell to Open,SELL_TO_OPEN,QQQ   250718P00500000,Equity Option,,200,1,2,0,0,100,QQQ,QQQ,07/18/25,500,Put,open-1,200,USD\n"
        "2025-06-03T14:00:00+0000,Trade,Sell to Open,SELL_TO_OPEN,SPXW  250603P06000000,Equity Option,,200,1,2,0,0,100,SPXW,SPX,06/03/25,6000,Put,index-1,200,USD\n"
        "2025-06-03T14:00:00+0000,Trade,Sell to Open,SELL_TO_OPEN,./ESU5 EW4N5 250725P6410,Future Option,,200,1,2,0,0,50,/ESU5,/ESU5,07/25/25,6410,Put,future-1,200,USD\n"
        "2025-06-03T14:00:00+0000,Money Movement,Deposit,,,,1000,,,,,,,,,,,,1000,USD\n",
        encoding="utf-8",
    )

    records = stock_option_history_records_from_csv(csv_path, {"SPX", "SPXW"})

    assert len(records) == 1
    assert records[0]["raw"]["underlying-symbol"] == "QQQ"
    assert records[0]["raw"]["price"] == 2.0


def test_stock_option_csv_parses_thousands_separators_in_money_columns(tmp_path):
    csv_path = tmp_path / "transactions.csv"
    csv_path.write_text(
        "Date,Type,Sub Type,Action,Symbol,Instrument Type,Description,Value,Quantity,Average Price,Commissions,Fees,Multiplier,Root Symbol,Underlying Symbol,Expiration Date,Strike Price,Call or Put,Order #,Total,Currency\n"
        '2025-08-21T22:00:00+0100,Receive Deliver,Cash Settled Assignment,,SPXW  250821P06385000,Equity Option,,"-1,483.00",1,,--,-5.00,100,SPXW,SPX,8/21/25,6385,PUT,,"-1,488.00",USD\n',
        encoding="utf-8",
    )

    records = stock_option_history_records_from_csv(csv_path)

    assert records[0]["raw"]["value"] == -1483.0
    assert records[0]["raw"]["net-value"] == -1488.0
    assert checklist_module.history_settlement_from_raw(records[0]["raw"]).net_value == -1483.0


def test_other_dashboard_imports_stock_option_csv_idempotently(monkeypatch, tmp_path):
    csv_path = tmp_path / "transactions.csv"
    header = "Date,Type,Sub Type,Action,Symbol,Instrument Type,Description,Value,Quantity,Average Price,Commissions,Fees,Multiplier,Root Symbol,Underlying Symbol,Expiration Date,Strike Price,Call or Put,Order #,Total,Currency\n"
    rows = [
        "2025-06-03T14:00:00+0000,Trade,Sell to Open,SELL_TO_OPEN,QQQ   250718P00500000,Equity Option,,200,1,2,0,0,100,QQQ,QQQ,07/18/25,500,Put,open-1,200,USD",
        "2025-06-03T14:00:00+0000,Trade,Buy to Open,BUY_TO_OPEN,QQQ   250718P00495000,Equity Option,,-100,1,1,0,0,100,QQQ,QQQ,07/18/25,495,Put,open-1,-100,USD",
        "2025-06-05T14:00:00+0000,Trade,Buy to Close,BUY_TO_CLOSE,QQQ   250718P00500000,Equity Option,,-70,1,0.7,0,0,100,QQQ,QQQ,07/18/25,500,Put,close-1,-70,USD",
        "2025-06-05T14:00:00+0000,Trade,Sell to Close,SELL_TO_CLOSE,QQQ   250718P00495000,Equity Option,,30,1,0.3,0,0,100,QQQ,QQQ,07/18/25,495,Put,close-1,30,USD",
    ]
    csv_path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    db_path = tmp_path / "journal.sqlite3"
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    first = import_other_history_trades_csv(csv_path, "acct")
    second = import_other_history_trades_csv(csv_path, "acct")

    assert first == (4, 1, 0)
    assert second == (4, 0, 1)
    imported = checklist_module.journal_db.list_trades({"limit": 10}, db_path)
    assert len(imported) == 1
    assert imported[0].symbol == "QQQ"
    assert imported[0].realised_pnl == 60.0


def test_other_dashboard_quick_command_defaults_to_one_year_history():
    args = build_parser().parse_args(["other-dashboard", "--no-open"])

    assert args.other_history_backfill_days == 365
    assert args.output == "other-trades-dashboard.html"
    assert args.open is False
    assert args.serve is True
    assert args.port == 8766
    assert args.transactions_csv is None


def test_other_dashboard_quiet_service_parser_and_dispatch_skip_initial_sync(monkeypatch):
    args = build_parser().parse_args(["other-dashboard", "--no-open", "--no-initial-sync"])
    events = []

    async def fake_sync(received):
        events.append(("sync", received.command))

    monkeypatch.setattr(checklist_module, "sync_journal", fake_sync)
    monkeypatch.setattr(checklist_module, "show_other_trades_dashboard", lambda received: events.append(("show", received.command)))

    import asyncio
    asyncio.run(checklist_module.dispatch_command(args))

    assert args.initial_sync is False
    assert args.dashboard_sync_enabled is True
    assert events == [("show", "other-dashboard")]


def test_other_dashboard_render_has_served_sync_lifecycle_and_query_preserving_reload():
    rendered = render_other_trades_dashboard_html([trade("SPY")], date(2026, 6, 1))

    assert 'data-upload-token="__INDEX_0DTE_UPLOAD_TOKEN__"' in rendered
    assert 'data-sync-journal' in rendered
    assert 'fetch(\'/api/sync-journal\'' in rendered
    assert 'fetch(\'/api/sync-journal/status\'' in rendered
    assert "window.location.reload()" in rendered


def test_other_trade_history_uses_semantic_result_labels():
    credit = replace(trade("SPY"), premium_capture=None, net_opening_cashflow=125.0)
    debit = replace(trade("AAPL"), opening_side="DEBIT", entry_credit=None, entry_debit=1.0, premium_capture=None)
    undefined = replace(trade("TSLA"), strategy_type="short-call", max_risk=None, premium_capture=None)
    active = replace(trade("MSFT"), status="ADJUSTED", closed_at=None, realised_pnl=20.0, realised_pnl_source="PARTIAL_FILL_RECONCILED")
    unreconciled = replace(trade("AMD", None), status="CLOSED")
    missing = replace(trade("QQQ"), entry_credit=None, net_opening_cashflow=None, premium_capture=None)
    missing_risk = replace(trade("IWM"), max_risk=None, premium_capture=None)

    rendered = "".join(checklist_module.render_other_trade_history_row(row) for row in [credit, debit, undefined, active, unreconciled, missing, missing_risk])

    assert "100%" in rendered
    assert rendered.count("N/A") >= 3
    assert "UNDEFINED" in rendered
    assert "OPEN" in rendered
    assert "UNRECONCILED" in rendered
    assert "Close date unavailable" in rendered
    assert "No matched close" in rendered
    assert "Not realised" in rendered
    assert "UNKNOWN" in rendered
    assert "Risk UNKNOWN" in rendered


def test_other_dashboard_server_regenerates_requested_month(monkeypatch, tmp_path):
    output = tmp_path / "other-dashboard.html"
    rendered_months = []

    def fake_write(path, account=None, month=None):
        rendered_months.append(month)
        path.write_text(f"month={month}", encoding="utf-8")
        return path

    class FakeServer:
        def __init__(self, render_month):
            self.render_month = render_month
            self.closed = False

        def serve_forever(self):
            assert self.render_month("2026-06") == "month=2026-06"
            raise KeyboardInterrupt

        def server_close(self):
            self.closed = True

    captured = {}

    def fake_create(
        path, screenshot_dir, port, render_month, host="127.0.0.1",
        sync_dashboard=None, performance_data=None, performance_report=None,
        other_trades_data=None, workspace_dir=None,
    ):
        captured["path"] = path
        captured["port"] = port
        captured["host"] = host
        captured["workspace_dir"] = workspace_dir
        captured["server"] = FakeServer(render_month)
        return captured["server"]

    monkeypatch.setattr(checklist_module, "write_other_trades_dashboard", fake_write)
    monkeypatch.setattr(checklist_module, "create_dashboard_server", fake_create)

    show_other_trades_dashboard(
        Namespace(
            output=str(output),
            account=None,
            month="2026-07",
            serve=True,
            port=8766,
            screenshot_dir=str(tmp_path / "images"),
            open=False,
        )
    )

    assert rendered_months == ["2026-07", "2026-06"]
    assert captured["path"] == output.resolve()
    assert captured["port"] == 8766
    assert captured["host"] == "127.0.0.1"
    assert captured["server"].closed is True


def test_other_dashboard_served_url_preserves_requested_month_in_trade_lab(monkeypatch, tmp_path):
    output = tmp_path / "other-dashboard.html"
    opened_urls = []
    printed = []

    def fake_write(path, account=None, month=None):
        path.write_text("ok", encoding="utf-8")
        return path

    class FakeServer:
        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(checklist_module, "write_other_trades_dashboard", fake_write)
    monkeypatch.setattr(checklist_module, "create_dashboard_server", lambda *args, **kwargs: FakeServer())
    monkeypatch.setattr(checklist_module.webbrowser, "open", lambda url: opened_urls.append(url))
    monkeypatch.setattr(checklist_module.console, "print", lambda obj: printed.append(str(getattr(obj, "renderable", obj))))

    show_other_trades_dashboard(
        Namespace(output=str(output), account=None, month="2025-02", serve=True, port=8877, open=True)
    )
    show_other_trades_dashboard(
        Namespace(output=str(output), account=None, month=None, serve=True, port=8877, open=True)
    )

    assert opened_urls == [
        "http://127.0.0.1:8877/?tab=calendar&month=2025-02",
        "http://127.0.0.1:8877/",
    ]
    assert any("http://127.0.0.1:8877/?tab=calendar&month=2025-02" in text for text in printed)
    assert any("Dashboard available at http://127.0.0.1:8877/\n" in text for text in printed)


def test_other_dashboard_passes_background_sync_callback(monkeypatch, tmp_path):
    output = tmp_path / "other-dashboard.html"
    captured = {}

    def fake_write(path, account=None, month=None):
        path.write_text("ok")
        return path

    class FakeServer:
        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    def fake_create(*args, **kwargs):
        captured.update(kwargs)
        return FakeServer()

    monkeypatch.setattr(checklist_module, "write_other_trades_dashboard", fake_write)
    api_calls = []

    def fake_api(db_path, account, resource, trade_id):
        api_calls.append((db_path, account, resource, trade_id))
        return {"trade_id": trade_id}

    monkeypatch.setattr(checklist_module, "other_trades_api_payload", fake_api)
    monkeypatch.setattr(checklist_module, "create_dashboard_server", fake_create)

    # The server start is intentionally interrupted after the callback is wired.
    show_other_trades_dashboard(Namespace(output=str(output), account="acct", month=None, serve=True, port=8766, open=False, dashboard_sync_enabled=True))

    assert callable(captured["sync_dashboard"])

    assert captured["other_trades_data"]("trade", "fixture-id") == {"trade_id": "fixture-id"}
    assert api_calls == [(checklist_module.DB_PATH, "acct", "trade", "fixture-id")]


def test_other_dashboard_performance_callback_reads_journal_fresh_and_scopes_account(monkeypatch, tmp_path):
    output = tmp_path / "other-dashboard.html"
    captured = {}
    journal = [replace(trade("SPY", 100.0), trade_id="a-spy", source_account="acct")]
    reads = []

    def fake_list_trades(filters, db_path):
        reads.append(db_path)
        return list(journal)

    class FakeServer:
        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    def fake_create(*args, **kwargs):
        captured.update(kwargs)
        return FakeServer()

    monkeypatch.setattr(checklist_module, "write_other_trades_dashboard", lambda path, account=None, month=None: path)
    monkeypatch.setattr(checklist_module, "create_dashboard_server", fake_create)
    monkeypatch.setattr(checklist_module.journal_db, "list_trades", fake_list_trades)
    show_other_trades_dashboard(Namespace(output=str(output), account="acct", month=None, serve=True, port=8766, open=False))

    journal.append(replace(trade("QQQ", 40.0), trade_id="a-qqq", source_account="acct"))
    journal.append(replace(trade("SPY", 999.0), trade_id="b-spy", source_account="other"))
    payload = captured["performance_data"]({"symbol": ["SPY"]})

    assert reads == [checklist_module.DB_PATH]
    assert payload["filters"] == {"strategy": [], "symbol": ["SPY"], "dte": [], "vix": []}
    assert payload["periods"]["all"]["summary"]["net"] == 100.0
    assert [option["key"] for option in payload["filter_options"]["symbol"]] == ["QQQ", "SPY"]


def test_index_zero_dte_dashboard_has_no_performance_endpoint(monkeypatch, tmp_path):
    output = tmp_path / "dashboard.html"
    output.write_text("ok")
    captured = {}

    class FakeServer:
        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    def fake_create(*args, **kwargs):
        captured.update(kwargs)
        return FakeServer()

    monkeypatch.setattr(checklist_module, "write_zero_dte_dashboard", lambda args: output)
    monkeypatch.setattr(checklist_module, "create_dashboard_server", fake_create)
    checklist_module.show_zero_dte_dashboard(Namespace(serve=True, port=8765, open=False, screenshot_dir=str(tmp_path / "s")))

    assert captured and "performance_data" not in captured and "performance_report" not in captured


def test_dashboard_sync_lock_refuses_contention_and_releases(monkeypatch, tmp_path):
    monkeypatch.setattr(checklist_module, "PRIVATE_DATA_ROOT", tmp_path / "private")
    monkeypatch.setattr(checklist_module, "PROJECT_ROOT", tmp_path / "project")

    with checklist_module.dashboard_sync_lock() as first:
        with checklist_module.dashboard_sync_lock() as second:
            assert first is True
            assert second is False
    with checklist_module.dashboard_sync_lock() as released:
        assert released is True


def test_other_dashboard_calendar_places_trades_on_close_date_and_matches_close_month():
    opened_march = replace(trade("INTC", -398.0, "2026-03-27T14:00:00+00:00"), closed_at="2026-04-24T15:00:00+00:00")
    closes_in_may = replace(trade("MRVL", 89.0, "2026-04-23T14:00:00+00:00"), closed_at="2026-05-20T15:00:00+00:00")
    same_day = trade("XSP", 38.0, "2026-04-10T14:00:00+00:00")
    still_open = trade("IWM", None, "2026-04-15T14:00:00+00:00")
    rows = [opened_march, closes_in_may, same_day, still_open]

    april = build_other_trades_calendar(rows, date(2026, 4, 1))
    month_total = sum(day.realised_pnl for day in april.days.values() if day.in_month)

    assert april.days[date(2026, 4, 24)].realised_pnl == -398.0
    assert april.days[date(2026, 4, 23)].trade_count == 0
    assert april.days[date(2026, 4, 15)].trade_count == 0
    assert april.trade_count == 2
    assert month_total == other_trades_monthly_net(rows, 2026)[date(2026, 4, 1)] == -360.0


def test_holding_period_weekday_and_average_hold_helpers():
    from journal.stats import entry_weekday, holding_bucket, holding_days

    same_day = trade("SPY", 50.0, "2026-06-03T14:00:00+00:00")  # a Wednesday
    held = replace(trade("QQQ", -20.0, "2026-06-01T14:00:00+00:00"), closed_at="2026-06-11T14:00:00+00:00")
    still_open = trade("IWM", None)

    assert holding_days(same_day) == 0
    assert holding_bucket(same_day) == "0-1d"
    assert holding_bucket(held) == "8-21d"
    assert holding_bucket(still_open) is None
    assert entry_weekday(same_day) == "Wed"
    assert performance_block([same_day, held]).average_hold_days == 5.0


def test_performance_payload_splits_periods_and_flags_leaks_and_edges():
    from tasty_checklist import other_trades_performance_payload

    def closed(symbol, pnl, day, strategy):
        stamp = f"{day}T14:00:00+00:00"
        return replace(trade(symbol, pnl, stamp), strategy_type=strategy, trade_id=f"{symbol}-{day}-{pnl}")

    # 10 iron flies losing money (leak) and 10 put spreads that rarely lose (edge).
    flies = [closed("SPY", 40.0 if i < 5 else -90.0, f"2025-03-{i + 1:02d}", "iron-fly") for i in range(10)]
    spreads = [closed("AAPL", 60.0 if i < 9 else -50.0, f"2026-10-{i + 1:02d}", "put-credit-spread") for i in range(10)]
    open_trade = replace(trade("NVDA", None), max_risk=None, strategy_type="short-put")

    payload = other_trades_performance_payload(flies + spreads + [open_trade], date(2026, 11, 16))
    periods = payload["periods"]

    assert periods["all"]["summary"]["n"] == 20
    assert periods["ytd"]["summary"]["n"] == 10
    assert periods["last90"]["summary"]["net"] == 490.0
    assert periods["ytd"]["months"][0]["month"] == "2026-01"
    assert len(periods["ytd"]["months"]) == 11
    assert periods["all"]["equity"][-1][1] == periods["all"]["summary"]["net"]
    insights = periods["all"]["insights"]
    assert insights[0]["kind"] == "leak" and insights[0]["subject"] == "Iron fly"
    assert insights[0]["text"] == "is losing -$250 over 10 trades"
    assert "avg loss $90 vs avg win $40" in insights[0]["detail"]
    assert any(item["kind"] == "edge" and item["subject"] == "Put credit spread" for item in insights)
    assert insights[-1]["kind"] == "info"
    assert payload["open"] == [{
        "symbol": "NVDA", "strategy": "Short put", "expiration": "2026-07-17", "risk": None, "risk_text": "Undefined",
    }]


def test_compact_strategy_chart_pools_rarely_traded_strategies():
    from tasty_checklist import compact_strategy_payload

    rows = [replace(trade(f"S{i}", 10.0), trade_id=f"main-{i}") for i in range(6)]
    rows += [replace(trade("A", 30.0), strategy_type="long-call", trade_id="a"), replace(trade("B", -5.0), strategy_type="short-call", trade_id="b")]

    compact = compact_strategy_payload(rows)

    assert [row["label"] for row in compact] == ["Put credit spread", "Other (small samples)"]
    assert compact[1]["n"] == 2 and compact[1]["net"] == 25.0


def performance_filter_rows() -> list[JournalTrade]:
    return [
        replace(trade("SPY", 100.0), trade_id="spy-pcs"),
        replace(trade("SPY", -50.0), trade_id="spy-ic", strategy_type="iron-condor", dte_at_entry=0),
        replace(trade("QQQ", 40.0), trade_id="qqq-pcs", dte_at_entry=5),
        replace(trade("IWM", 30.0), trade_id="iwm-ic", strategy_type="iron-condor"),
        replace(trade("spy", None), trade_id="spy-open"),
    ]


def test_filter_performance_rows_ors_within_and_ands_across_dimensions():
    rows = performance_filter_rows()
    ids = lambda items: [item.trade_id for item in items]

    assert ids(checklist_module.filter_performance_rows(rows, set(), set(), set())) == ids(rows)
    assert ids(checklist_module.filter_performance_rows(rows, {"put-credit-spread", "iron-condor"}, set(), set())) == ids(rows)
    assert ids(checklist_module.filter_performance_rows(rows, set(), {"SPY", "QQQ"}, set())) == ["spy-pcs", "spy-ic", "qqq-pcs", "spy-open"]
    assert ids(checklist_module.filter_performance_rows(rows, {"iron-condor"}, {"SPY"}, set())) == ["spy-ic"]
    assert ids(checklist_module.filter_performance_rows(rows, set(), {"SPY"}, {"31+"})) == ["spy-pcs", "spy-open"]
    assert checklist_module.filter_performance_rows(rows, {"no-such-strategy"}, set(), set()) == []


def test_performance_payload_echoes_filters_and_builds_options_from_unfiltered_rows():
    # Keep the empty-VIX fixture independent of any private history on this host.
    rows = performance_filter_rows()
    unfiltered = checklist_module.other_trades_performance_payload(rows, date(2026, 6, 30), vix_history={})

    assert unfiltered["filters"] == {"strategy": [], "symbol": [], "dte": [], "vix": []}
    assert unfiltered["filter_options"] == {
        "strategy": [
            {"key": "iron-condor", "label": "Iron condor", "n": 2},
            {"key": "put-credit-spread", "label": "Put credit spread", "n": 2},
        ],
        "symbol": [
            {"key": "SPY", "label": "SPY", "n": 2},
            {"key": "IWM", "label": "IWM", "n": 1},
            {"key": "QQQ", "label": "QQQ", "n": 1},
        ],
        "dte": [
            {"key": "0DTE", "label": "0 DTE", "n": 1},
            {"key": "1-7", "label": "1–7 DTE", "n": 1},
            {"key": "31+", "label": "31+ DTE", "n": 2},
        ],
        "vix": [],
    }

    filtered = checklist_module.other_trades_performance_payload(
        rows, date(2026, 6, 30), {"symbol": ["spy"], "strategy": ["put-credit-spread"]}, vix_history={},
    )
    assert filtered["filters"] == {"strategy": ["put-credit-spread"], "symbol": ["SPY"], "dte": [], "vix": []}
    assert filtered["filter_options"] == unfiltered["filter_options"]
    assert filtered["periods"]["all"]["summary"]["n"] == 1
    assert filtered["periods"]["all"]["summary"]["net"] == 100.0
    assert [item["symbol"] for item in filtered["open"]] == ["SPY"]

    no_open = checklist_module.other_trades_performance_payload(rows, date(2026, 6, 30), {"symbol": ["QQQ"]}, vix_history={})
    assert no_open["open"] == []


def test_performance_payload_rejects_unknown_dte_bucket():
    import pytest

    with pytest.raises(ValueError, match="Unknown DTE filter"):
        checklist_module.other_trades_performance_payload(performance_filter_rows(), date(2026, 6, 30), {"dte": ["2-5"]})


def test_performance_payload_includes_calendar_year_periods_loss_severity_and_plan_adherence():
    rows = [
        # 2025: 45 DTE winner closed >=21 DTE remaining, and a small <25% max-risk loss.
        replace(
            trade("SPY", 60.0, "2025-05-01T14:00:00+00:00"),
            trade_id="y25-win",
            closed_at="2025-05-12T14:00:00+00:00",
            expiration="2025-06-20",
            dte_at_entry=50,
            max_risk=300.0,
        ),
        replace(
            trade("QQQ", -45.0, "2025-06-01T14:00:00+00:00"),
            trade_id="y25-small-loss",
            closed_at="2025-06-15T14:00:00+00:00",
            expiration="2025-07-18",
            dte_at_entry=47,
            max_risk=300.0,
        ),
        # 2026: 45 DTE held past 21 DTE + rolled 3-order iron condor at >=90% max risk, plus a 0DTE loss and a 2-order calendar win.
        replace(
            trade("INTC", -280.0, "2026-03-27T14:00:00+00:00"),
            trade_id="y26-rolled-ic",
            strategy_type="iron-condor",
            closed_at="2026-04-28T14:00:00+00:00",
            expiration="2026-05-15",
            dte_at_entry=49,
            max_risk=300.0,
            tags="[OTHER-TRADES] [MULTI-ORDER-LIFECYCLE]",
            notes="INTC history lifecycle; orders 101+102+103; lifecycle complete",
        ),
        replace(
            trade("XSP", -150.0, "2026-04-07T14:00:00+00:00"),
            trade_id="y26-0dte",
            closed_at="2026-04-07T21:00:00+00:00",
            expiration="2026-04-07",
            dte_at_entry=0,
            max_risk=150.0,
        ),
        replace(
            trade("CRM", 70.0, "2026-05-27T14:00:00+00:00"),
            trade_id="y26-calendar",
            strategy_type="put-calendar",
            closed_at="2026-05-28T14:00:00+00:00",
            expiration="2026-06-05",
            dte_at_entry=9,
            max_risk=120.0,
            tags="[OTHER-TRADES] [MULTI-ORDER-LIFECYCLE]",
            notes="CRM history lifecycle; orders 201+202; lifecycle complete",
        ),
    ]

    payload = checklist_module.other_trades_performance_payload(rows, date(2026, 11, 28))

    assert [item["key"] for item in payload["year_periods"]] == ["ytd", "y2025"]
    assert payload["periods"]["y2025"]["label"] == "2025"
    assert payload["periods"]["y2025"]["summary"]["net"] == 15.0
    assert payload["periods"]["ytd"]["summary"]["net"] == -360.0

    sev25 = payload["periods"]["y2025"]["loss_severity"]
    sev26 = payload["periods"]["ytd"]["loss_severity"]
    assert sev25["severe_n"] == 0 and sev25["covered"] == 1
    assert sev26["severe_n"] == 2 and sev26["max_n"] == 2 and sev26["max_net"] == -430.0

    plan25 = payload["periods"]["y2025"]["plan_adherence"]
    plan26 = payload["periods"]["ytd"]["plan_adherence"]
    assert plan25["dte_21_closed_ge_21"]["n"] == 2 and plan25["dte_21_closed_ge_21"]["net"] == 15.0
    assert plan26["dte_21_held_lt_21"]["n"] == 1 and plan26["dte_21_held_lt_21"]["net"] == -280.0
    assert plan26["short_dated"]["n"] == 1 and plan26["short_dated"]["net"] == -150.0
    # 2-order put-calendar is NOT counted as a rolled defined-risk lifecycle; 3-order iron condor IS.
    assert plan26["rolled_defined_risk"]["n"] == 1 and plan26["rolled_defined_risk"]["net"] == -280.0


def test_performance_yoy_bridge_exact_decomposition_with_breakevens():
    base = performance_block([
        replace(trade("A", 60.0), trade_id="b1"),
        replace(trade("B", 40.0), trade_id="b2"),
        replace(trade("C", -50.0), trade_id="b3"),
        replace(trade("D", 0.0), trade_id="b4"),
    ])
    curr = performance_block([
        replace(trade("A", 50.0), trade_id="c1"),
        replace(trade("B", 50.0), trade_id="c2"),
        replace(trade("C", -120.0), trade_id="c3"),
        replace(trade("D", -100.0), trade_id="c4"),
        replace(trade("E", 0.0), trade_id="c5"),
    ])
    bridge = checklist_module.performance_yoy_bridge(
        checklist_module.performance_block_payload(base),
        checklist_module.performance_block_payload(curr),
    )

    assert bridge is not None
    reconstructed = bridge["base_net"] + bridge["volume"] + bridge["win_rate"] + bridge["avg_win"] + bridge["avg_loss"]
    assert abs(reconstructed - bridge["curr_net"]) < 0.05
    assert bridge["avg_loss"] < 0


def test_build_other_trades_performance_report():
    rows = [
        replace(trade("SPY", 100.0, "2025-05-01T14:00:00+00:00"), trade_id="r1", closed_at="2025-05-10T14:00:00+00:00", expiration="2025-06-20", dte_at_entry=50),
        replace(trade("QQQ", -120.0, "2026-04-01T14:00:00+00:00"), trade_id="r2", closed_at="2026-04-28T14:00:00+00:00", expiration="2026-05-15", dte_at_entry=44),
    ]
    snapshot = AccountBalanceSnapshot("acct", "2026-11-28", 3100.0, "2026-11-28T08:00:00+00:00")
    payload = checklist_module.other_trades_performance_payload(rows, date(2026, 11, 28))
    report = checklist_module.build_other_trades_performance_report(payload, snapshot=snapshot, period_key="ytd")

    assert report["filename_html"] == "other-trades-performance-report-2026-11-28.html"
    assert report["filename_md"] == "other-trades-performance-report-2026-11-28.md"
    assert "Year-over-Year Comparison (2026 YTD vs 2025)" in report["markdown"]
    assert "P&L Bridge Decomposition" in report["markdown"]
    assert "30+ DTE closed ≥21 DTE left" in report["markdown"]
    assert "$3,100.00" in report["markdown"]
    assert "Year-over-Year Comparison (2026 YTD vs 2025)" in report["html"]
    assert "P&amp;L Bridge Decomposition" in report["html"]


def test_adjustment_pnl_unknown_long_and_short_markers_are_both_recognised():
    from journal.stats import has_unknown_adjustment_pnl, is_marker_excluded, stat_block

    short_tag = replace(trade("SPY", None), status="OPEN", tags="[ADJ-PNL-UNKNOWN]", max_risk=250.0)
    in_place_open = replace(trade("GM", None), status="ADJUSTED", tags="[ADJUSTMENT-PNL-UNKNOWN]", max_risk=300.0)
    closed_flagged = replace(trade("SPXW", -90.0), status="CLOSED", tags="[REVIEW] [ADJUSTMENT-PNL-UNKNOWN]", max_risk=None)

    assert is_marker_excluded(short_tag) is True
    # In-place [ADJUSTMENT-PNL-UNKNOWN] stays on the active lifecycle row so open_trades still counts it.
    assert is_marker_excluded(in_place_open) is False
    assert has_unknown_adjustment_pnl(short_tag) is True
    assert has_unknown_adjustment_pnl(in_place_open) is True
    assert has_unknown_adjustment_pnl(closed_flagged) is True

    summary = stat_block([short_tag, in_place_open, closed_flagged])
    assert summary.open_trades == 1
    assert summary.adjusted_trades == 3

    payload = checklist_module.other_trades_performance_payload([closed_flagged], date(2026, 11, 28))
    assert payload["periods"]["all"]["adj_unknown"] == 1


def test_vix_history_parsing_regimes_filtering_and_report_integration(tmp_path):
    import pytest
    from tasty.vix import (
        load_vix_history,
        parse_vix_history_csv,
        vix_change_bucket,
        vix_close_on_or_near,
        vix_regime,
        vix_series_for_range,
    )

    csv_text = (
        "DATE,OPEN,HIGH,LOW,CLOSE\n"
        "03/27/2026,28.0,31.6,27.5,31.05\n"
        "04/24/2026,19.1,19.8,18.2,18.71\n"
        "2026-05-01,16.5,17.2,16.1,16.99\n"
        "2026-05-15,15.5,16.0,15.0,15.20\n"
    )
    cache_file = tmp_path / "vix-history.csv"
    cache_file.write_text(csv_text, encoding="utf-8")
    vix_map = load_vix_history(cache_file)

    assert len(vix_map) == 4
    assert vix_map == parse_vix_history_csv(csv_text)
    # Weekend fallback (2026-03-28 is Saturday -> Friday 2026-03-27)
    assert vix_close_on_or_near(vix_map, date(2026, 3, 28)) == 31.05
    assert vix_regime(14.2) == "<15"
    assert vix_regime(16.99) == "15-20"
    assert vix_regime(22.5) == "20-25"
    assert vix_regime(31.05) == "25+"
    assert vix_change_bucket(31.05, 18.71) == "CRUSH"
    assert vix_change_bucket(16.99, 15.20) == "DOWN"
    assert vix_change_bucket(15.20, 17.50) == "FLAT_UP"
    assert vix_change_bucket(16.00, 21.00) == "SPIKE"
    assert len(vix_series_for_range(vix_map, date(2026, 3, 27), date(2026, 5, 15))) == 4

    rows = [
        replace(
            trade("INTC", -398.0, "2026-03-27T14:00:00+00:00"),
            trade_id="high-vix",
            strategy_type="iron-condor",
            closed_at="2026-04-24T15:00:00+00:00",
        ),
        replace(
            trade("SPY", 80.0, "2026-05-01T14:00:00+00:00"),
            trade_id="normal-vix",
            closed_at="2026-05-15T15:00:00+00:00",
        ),
    ]
    payload = checklist_module.other_trades_performance_payload(rows, date(2026, 11, 29), vix_history=vix_map)

    assert payload["vix_available"] is True
    assert [opt["key"] for opt in payload["filter_options"]["vix"]] == ["15-20", "25+"]
    all_period = payload["periods"]["all"]
    assert all_period["equity"][0][5:] == [31.05, 18.71]
    assert all_period["equity"][1][5:] == [16.99, 15.2]
    assert [row["key"] for row in all_period["groups"]["vix"]] == ["15-20", "25+"]
    assert [row["key"] for row in all_period["groups"]["vix_change"]] == ["CRUSH", "DOWN"]
    assert all_period["plan_adherence"]["vix_lt_20"]["net"] == 80.0
    assert all_period["plan_adherence"]["vix_ge_20"]["net"] == -398.0

    filtered = checklist_module.other_trades_performance_payload(
        rows, date(2026, 11, 29), {"vix": ["25+"]}, vix_history=vix_map,
    )
    assert filtered["filters"]["vix"] == ["25+"]
    assert filtered["periods"]["all"]["summary"]["n"] == 1
    assert filtered["periods"]["all"]["summary"]["net"] == -398.0

    with pytest.raises(ValueError, match="Unknown VIX filter"):
        checklist_module.other_trades_performance_payload(rows, date(2026, 11, 29), {"vix": ["99+"]}, vix_history=vix_map)

    report = checklist_module.build_other_trades_performance_report(payload, period_key="all")
    assert "By Entry VIX Regime" in report["markdown"]
    assert "VIX 25+ (High Vol)" in report["markdown"]
    assert "By Entry VIX Regime" in report["html"]


def test_expiry_csv_verifies_both_legs_and_uses_broker_rounding(tmp_path, monkeypatch):
    path = tmp_path / "expiry.csv"
    database = tmp_path / "journal.sqlite3"
    monkeypatch.setattr(checklist_module, "DB_PATH", database)
    path.write_text(
        "Date,Type,Sub Type,Action,Symbol,Instrument Type,Value,Quantity,Average Price,Commissions,Fees,Multiplier,Root Symbol,Underlying Symbol,Order #,Total,Currency\n"
        "2026-03-06T21:00:00Z,Receive Deliver,Expiration,SELL_TO_CLOSE,QQQ 260306C00550000,Equity Option,0,1,0,--,0,100,QQQ,QQQ,,0,USD\n"
        "2026-03-06T21:00:00Z,Receive Deliver,Expiration,SELL_TO_CLOSE,QQQ 260306P00450000,Equity Option,0,1,0,--,0,100,QQQ,QQQ,,0,USD\n"
        "2026-03-03T15:00:00Z,Trade,Buy to Open,BUY_TO_OPEN,QQQ 260306C00550000,Equity Option,-30,1,30,-1,-0.123,100,QQQ,QQQ,777,-31.12,USD\n"
        "2026-03-03T15:00:00Z,Trade,Buy to Open,BUY_TO_OPEN,QQQ 260306P00450000,Equity Option,-60,1,60,-1,-0.123,100,QQQ,QQQ,777,-61.12,USD\n",
        encoding="utf-8",
    )
    assert import_other_history_trades_csv(path, "acct") == (4, 1, 0)
    assert import_other_history_trades_csv(path, "acct") == (4, 0, 1)
    facts = checklist_module.other_trades_api_payload(database, "acct", "facts")["trades"]
    assert len(facts) == 1
    row = facts[0]
    assert row["strategy_type"] == "long-strangle"
    assert row["realised_pnl_source"] == "EXPIRED"
    assert row["gross_pnl"] == -90 and row["after_cost_pnl"] == -92.24
    assert row["fees"] == {"commission": 2, "other_fees": 0.24, "total": 2.24}
    assert row["fee_match_status"] == "verified"
    detail = checklist_module.other_trades_api_payload(database, "acct", "trade", row["trade_id"])
    assert len(detail["matched_fills"]) == 4
    assert checklist_module.csv_evidence.covered_orders(database, "other") == {}
    with journal_db.connect(database) as conn:
        conn.execute("UPDATE trades SET realised_pnl=-99")
    assert checklist_module.csv_evidence.covered_orders(database, "acct") == {}
    changed = checklist_module.other_trades_api_payload(database, "acct", "facts")["trades"][0]
    assert changed["after_cost_pnl"] is None


def test_settlement_cannot_consume_more_contracts_than_opened():
    records = xsp_expiry_settlement_records()
    records[2]["raw"]["quantity"] = 2
    assert other_history_trades_from_records(records, "acct", [])[0] == []
