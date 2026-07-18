from argparse import Namespace
from dataclasses import replace
from datetime import date

from journal.models import JournalTrade
import tasty_checklist as checklist_module
from tasty_checklist import (
    build_other_trades_calendar,
    build_parser,
    equivalent_history_trade_exists,
    other_history_trades_from_records,
    other_trades_monthly_net,
    other_trades_rows,
    render_other_trades_dashboard_html,
    show_other_trades_dashboard,
)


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


def test_other_dashboard_excludes_all_requested_index_families():
    rows = other_trades_rows([trade("SPY"), trade("SPX"), trade("SPXW"), trade("XSP"), trade("RUTW")])

    assert [row.symbol for row in rows] == ["SPY"]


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
        trade("SPX", 999.0),
        trade("AAPL", None, "2026-07-09T14:00:00+00:00"),
    ]

    monthly = other_trades_monthly_net(trades, 2026)
    rendered = render_other_trades_dashboard_html(trades, date(2026, 7, 1))

    assert len(monthly) == 12
    assert monthly[date(2026, 6, 1)] == 125.0
    assert monthly[date(2026, 7, 1)] == -75.0
    assert rendered.count('class="month-summary ') == 12
    assert "12-month view" in rendered
    assert "2026 monthly net P/L" in rendered
    assert 'href="?month=2026-06&amp;view=calendar"' in rendered
    assert "+$125" in rendered
    assert "-$75" in rendered
    assert "<strong>$0</strong>" in rendered


def test_other_dashboard_renders_history_and_backfilled_metrics():
    rendered = render_other_trades_dashboard_html([trade("SPY")], date(2026, 6, 1))

    assert "All Other Trades" in rendered
    assert "SPX, XSP and RUT" in rendered
    assert "Win Rate" in rendered
    assert "Avg Premium Capture" in rendered
    assert "SPY" in rendered
    assert "44 DTE" in rendered
    assert "Fill Reconciled" in rendered
    assert '<meta http-equiv="refresh"' not in rendered
    assert "window.setTimeout(()=>window.location.reload(),30000)" in rendered
    assert "url.searchParams.set('symbol',symbol.value)" in rendered
    assert "url.searchParams.set('strategy',strategy.value)" in rendered
    assert "requestedSymbol=params.get('symbol')" in rendered
    assert "requestedStrategy=params.get('strategy')" in rendered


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


def test_other_dashboard_quick_command_defaults_to_one_year_history():
    args = build_parser().parse_args(["other-dashboard", "--no-open"])

    assert args.other_history_backfill_days == 365
    assert args.output == "other-trades-dashboard.html"
    assert args.open is False
    assert args.serve is True
    assert args.port == 8766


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

    def fake_create(path, screenshot_dir, port, render_month, host="127.0.0.1"):
        captured["path"] = path
        captured["port"] = port
        captured["host"] = host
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
