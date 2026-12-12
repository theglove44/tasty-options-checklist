from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import tasty_checklist as checklist
from journal import db
from journal.models import TradeMark


@pytest.fixture
def journal(tmp_path, monkeypatch):
    path = tmp_path / "fixture.sqlite"
    monkeypatch.setattr(checklist, "DB_PATH", path)
    expiration = date.today() + timedelta(days=30)
    leg = checklist.PositionLeg(
        symbol="TEST OPTION", streamer_symbol=".TEST", underlying="TEST",
        expiration=expiration, option_type="call", strike=100, quantity=1,
        average_open_price=2.0, current_mark=99.0,
    )
    strategy, = checklist.group_open_strategies([leg])
    trade = checklist.journal_trade_from_strategy(strategy, "fixture", date.today())
    return path, strategy, trade


def test_mark_migration_upsert_order_and_excursion(journal):
    path, _, trade = journal
    db.upsert_trade(trade, path)
    with closing(db.connect(path)) as conn, conn:
        conn.execute("DROP TABLE trade_marks")
    assert db.list_trade_marks(trade.trade_id, path) == []
    db.init_db(path)
    db.init_db(path)
    day_one = TradeMark(trade.trade_id, "2026-01-05", "2026-01-05T20:00:00+00:00", None, 170, -30, -0.15, 11, None, "monitor")
    day_two = replace(day_one, mark_date="2026-01-06", captured_at="2026-01-06T21:00:00+00:00", mark_value=235, unrealised_pnl=35, pnl_pct_of_max=0.175)
    revised = replace(day_one, captured_at="2026-01-05T21:00:00+00:00", mark_value=175, unrealised_pnl=-25, pnl_pct_of_max=-0.125)
    for mark in (day_two, day_one, revised, day_one, revised):
        db.upsert_trade_mark(mark, path)
    marks = db.list_trade_marks(trade.trade_id, path)
    assert marks == [revised, day_two]
    assert db.trade_mark_excursion(marks) == {"mae": -25, "mfe": 35, "mark_count": 2}
    db.upsert_trade(replace(trade, status="CLOSED"), path)
    db.upsert_trade_mark(replace(day_two, mark_date="2026-01-07"), path)
    assert db.list_trade_marks(trade.trade_id, path) == marks


@pytest.mark.parametrize("degraded", [False, True])
@pytest.mark.asyncio
async def test_sync_captures_entry_and_preserves_it(journal, monkeypatch, degraded):
    path, strategy, trade = journal
    monkeypatch.setattr(checklist.Settings, "from_env", lambda: SimpleNamespace(account_number=None))
    monkeypatch.setattr(checklist, "make_session", lambda _: object())
    monkeypatch.setattr(checklist, "get_account", AsyncMock(return_value=SimpleNamespace(account_number="fixture")))
    state = checklist.PortfolioState(net_liq=50_000, open_positions=1, open_risk=200)
    spots = {} if degraded else {"TEST": 101.0}
    monkeypatch.setattr(checklist, "live_open_strategy_context", AsyncMock(return_value=(state, [strategy], {}, {}, spots)))
    metrics = AsyncMock(return_value={"TEST": 0.0})
    if degraded:
        metrics.side_effect = TimeoutError
    monkeypatch.setattr(checklist, "collect_ivrs", metrics)
    args = SimpleNamespace(account=None, quote_timeout=1, debug=False, index_0dte_backfill_days=0, no_dashboard=True)

    await checklist.sync_journal(args)
    stored = db.get_trade(trade.trade_id, path)
    assert stored.underlying_price_entry == (None if degraded else 101.0)
    assert stored.ivr_entry == (None if degraded else 0.0)
    metrics.side_effect = None
    metrics.return_value = {"TEST": 40.0}
    spots["TEST"] = 110.0
    await checklist.sync_journal(args)
    metrics.assert_awaited_once()
    assert db.get_trade(trade.trade_id, path) == stored


@pytest.mark.parametrize("case, expected", [("recent", 105.0), ("old", None), ("missing", None), ("preserved", 103.0)])
@pytest.mark.asyncio
async def test_reconciliation_records_only_available_recent_exit_spot(journal, monkeypatch, case, expected):
    path, strategy, trade = journal
    recorded = 103.0 if case == "preserved" else None
    db.upsert_trade(replace(trade, opened_at=(date.today() - timedelta(days=2)).isoformat(), underlying_price_exit=recorded), path)
    now = datetime.now(timezone.utc)
    executed = now - (timedelta(days=1) if case == "old" else timedelta(seconds=20))
    leg, = strategy.legs
    fill = checklist.ClosingFill("TEST", strategy.expiration, "call", leg.strike, "Sell to Close", 1, 2.5, executed)
    monkeypatch.setattr(checklist, "fetch_recent_closing_fills", AsyncMock(return_value=[fill]))
    market = AsyncMock(return_value={} if case == "missing" else {"TEST": checklist.QuotePoint(symbol="TEST", bid=104, ask=106)})
    monkeypatch.setattr(checklist, "collect_quotes", market)

    assert await checklist.reconcile_missing_journal_trades(object(), object(), set(), "fixture", now.isoformat()) == (1, 0)
    stored = db.get_trade(trade.trade_id, path)
    assert stored.status == "CLOSED"
    assert stored.underlying_price_exit == expected
    assert market.await_count == (1 if case in {"recent", "missing"} else 0)


def test_capture_requires_good_quotes_and_matching_open_journal(journal):
    path, strategy, trade = journal
    db.upsert_trade(trade, path)
    captured = datetime.combine(date.today(), datetime.min.time(), timezone.utc) + timedelta(days=1, hours=1)
    quotes = {"TEST": checklist.QuotePoint(symbol="TEST", last=102), ".TEST": checklist.QuotePoint(symbol=".TEST", bid=2.25, ask=2.5)}
    checklist.record_open_trade_marks([strategy], quotes, "other-account", "monitor", captured)
    checklist.record_open_trade_marks([strategy], {"TEST": quotes["TEST"]}, "fixture", "monitor", captured)
    assert db.list_trade_marks(trade.trade_id, path) == []

    checklist.record_open_trade_marks([strategy], quotes, "fixture", "monitor", captured)
    mark, = db.list_trade_marks(trade.trade_id, path)
    assert mark.mark_date == date.today().isoformat()
    assert (mark.underlying_price, mark.mark_value, mark.unrealised_pnl, mark.pnl_pct_of_max) == (102.0, 225.0, 25.0, 0.125)
    assert mark.dte_remaining == 30
    quotes[".TEST"] = checklist.QuotePoint(symbol=".TEST", bid=3, ask=1)
    checklist.record_open_trade_marks([strategy], quotes, "fixture", "alert-stream", captured + timedelta(minutes=1))
    assert db.list_trade_marks(trade.trade_id, path) == [mark]


@pytest.mark.asyncio
async def test_alert_stream_records_mark_from_its_quote_cache(journal, monkeypatch):
    import asyncio
    from tasty import stream_alerts

    path, strategy, trade = journal
    db.upsert_trade(trade, path)
    cache = stream_alerts.QuoteCache()
    await cache.update(".TEST", bid=2.25, ask=2.5, last=None)
    await cache.update("TEST", bid=100, ask=102, last=None)
    shutdown = asyncio.Event()

    def send(*args, **kwargs):
        if db.list_trade_marks(trade.trade_id, path):
            shutdown.set()
        return []

    monkeypatch.setattr(stream_alerts, "send_trade_alerts", send)
    await asyncio.wait_for(
        stream_alerts._evaluation_loop(
            [strategy], cache, shutdown, 0.01, SimpleNamespace(), None,
            market_hours_only=False, source_account="fixture",
        ),
        timeout=3,
    )
    mark, = db.list_trade_marks(trade.trade_id, path)
    assert (mark.source, mark.underlying_price, mark.unrealised_pnl) == ("alert-stream", 101, 25)
