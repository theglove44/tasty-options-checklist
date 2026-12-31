import asyncio
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import tasty_checklist as checklist
from journal import db
from journal.models import EntryIvrObservation
from tasty import stream_alerts

ACCOUNT = "fixture"
# 15:30 UTC is mid-session in New York all year.
OPENED = datetime(2026, 12, 29, 15, 30, tzinfo=timezone.utc)


def strategy_for(root="TEST", opened_at=OPENED):
    leg = checklist.PositionLeg(
        symbol=f"{root} OPTION", streamer_symbol=f".{root}", underlying=root,
        expiration=date.today() + timedelta(days=30), option_type="call", strike=100, quantity=1,
        average_open_price=2.0, created_at=opened_at,
    )
    strategy, = checklist.group_open_strategies([leg])
    return strategy


def observation(symbol="TEST", opened_at=OPENED, ivr=42.0):
    return EntryIvrObservation(ACCOUNT, symbol, opened_at.isoformat(), opened_at.isoformat(), ivr)


@pytest.fixture
def path(tmp_path, monkeypatch):
    path = tmp_path / "fixture.sqlite"
    db.init_db(path)
    monkeypatch.setattr(checklist, "DB_PATH", path)
    return path


@pytest.fixture
def ivrs(monkeypatch):
    mock = AsyncMock(return_value={"TEST": 42.0, "SPX": 31.77})
    monkeypatch.setattr(checklist, "collect_ivrs", mock)
    return mock


def capture(strategies, now=OPENED + timedelta(seconds=45), account=ACCOUNT):
    return asyncio.run(checklist.capture_entry_ivrs(object(), strategies, account, now))


def test_capture_stores_first_reading_once(path, ivrs):
    assert capture([strategy_for()]) == 1
    ivrs.return_value = {"TEST": 99.0}
    assert capture([strategy_for()], OPENED + timedelta(minutes=2)) == 0
    ivrs.assert_awaited_once()
    row, = db.list_entry_ivrs(ACCOUNT, path)
    assert (row.symbol, row.ivr) == ("TEST", 42.0)
    assert row.opened_at == OPENED.isoformat()
    assert row.observed_at == (OPENED + timedelta(seconds=45)).isoformat()
    db.record_entry_ivr(observation(ivr=1.0), path)
    assert db.list_entry_ivrs(ACCOUNT, path) == [row]


def test_capture_reads_weekly_index_roots_from_the_index(path, ivrs):
    assert capture([strategy_for("SPXW")]) == 1
    assert ivrs.await_args.args[1] == ["SPX"]
    assert [(row.symbol, row.ivr) for row in db.list_entry_ivrs(ACCOUNT, path)] == [("SPX", 31.77)]


@pytest.mark.parametrize("ivr", [None, float("nan")])
def test_capture_retries_until_a_rank_is_available(path, ivrs, ivr):
    ivrs.return_value = {"TEST": ivr}
    assert capture([strategy_for()]) == 0
    assert db.list_entry_ivrs(ACCOUNT, path) == []
    ivrs.return_value = {"TEST": 0.0}
    assert capture([strategy_for()]) == 1


def test_capture_skips_positions_it_cannot_date_to_today(path, ivrs):
    assert capture([strategy_for(opened_at=None), strategy_for(opened_at=OPENED - timedelta(days=1))]) == 0
    assert capture([strategy_for()], account=None) == 0
    ivrs.assert_not_awaited()


def test_missing_journal_or_table_is_empty(tmp_path, path, ivrs, monkeypatch):
    with db.connect(path) as conn:
        conn.execute("DROP TABLE entry_ivr_observations")
    assert db.list_entry_ivrs(ACCOUNT, path) == []
    absent = tmp_path / "absent.sqlite"
    assert db.list_entry_ivrs(ACCOUNT, absent) == []
    monkeypatch.setattr(checklist, "DB_PATH", absent)
    assert capture([strategy_for()]) == 0
    assert not absent.exists()


@pytest.mark.parametrize("symbol, opened_at, expected", [
    ("SPX", OPENED - timedelta(seconds=1), 20.0),
    ("SPXW", OPENED.astimezone(timezone(timedelta(hours=-5))), 20.0),
    ("SPX", OPENED + timedelta(minutes=50), 30.0),
    ("SPX", OPENED + timedelta(minutes=30), None),
    ("OTHER", OPENED, None),
    ("SPX", datetime(2026, 12, 29), None),
    ("SPX", None, None),
])
def test_observed_entry_ivr_needs_same_symbol_and_close_open_time(symbol, opened_at, expected):
    rows = [observation("SPX", ivr=20.0), observation("SPX", OPENED + timedelta(minutes=52), 30.0)]
    assert checklist.observed_entry_ivr(rows, symbol, opened_at) == expected


def test_attach_fills_only_missing_values_for_the_account(path):
    base = replace(
        checklist.journal_trade_from_strategy(strategy_for(), ACCOUNT, date.today()),
        status="CLOSED", opened_at=OPENED.isoformat(),
    )
    trades = {
        "history": base,
        "recorded": replace(base, ivr_entry=10.0),
        "date-only": replace(base, opened_at="2026-12-29"),
        "other-account": replace(base, source_account="other"),
    }
    for trade_id, trade in trades.items():
        db.upsert_trade(replace(trade, trade_id=trade_id), path)
    assert checklist.attach_entry_ivrs(ACCOUNT, {}) == 0
    db.record_entry_ivr(observation(), path)
    assert checklist.attach_entry_ivrs(ACCOUNT, {}) == 1
    assert checklist.attach_entry_ivrs(ACCOUNT, {}) == 0
    stored = {trade_id: db.get_trade(trade_id, path).ivr_entry for trade_id in trades}
    assert stored == {"history": 42.0, "recorded": 10.0, "date-only": None, "other-account": None}


@pytest.mark.parametrize("age_days, observed, expected", [
    (0, True, 42.0), (2, True, 42.0), (0, False, 55.0), (2, False, None), (None, False, 55.0),
])
def test_sync_prefers_the_reading_from_the_open(path, monkeypatch, age_days, observed, expected):
    opened_at = None if age_days is None else datetime.now(timezone.utc) - timedelta(days=age_days)
    strategy = strategy_for(opened_at=opened_at)
    if observed:
        db.record_entry_ivr(observation(opened_at=opened_at), path)
    state = checklist.PortfolioState(net_liq=50_000, open_positions=1, open_risk=200)
    monkeypatch.setattr(checklist.Settings, "from_env", lambda: SimpleNamespace(account_number=None))
    monkeypatch.setattr(checklist, "make_session", lambda _: object())
    monkeypatch.setattr(checklist, "get_account", AsyncMock(return_value=SimpleNamespace(account_number=ACCOUNT)))
    monkeypatch.setattr(checklist, "live_open_strategy_context", AsyncMock(return_value=(state, [strategy], {}, {}, {})))
    monkeypatch.setattr(checklist, "collect_ivrs", AsyncMock(return_value={"TEST": 55.0}))
    args = SimpleNamespace(account=None, quote_timeout=1, debug=False, index_0dte_backfill_days=0, no_dashboard=True)
    asyncio.run(checklist.sync_journal(args))
    trade, = db.open_trades(ACCOUNT, path)
    assert trade.ivr_entry == expected


def test_sync_attaches_reading_to_trade_closed_before_sync(path, monkeypatch):
    db.record_entry_ivr(observation("SPX"), path)
    trade = replace(
        checklist.journal_trade_from_strategy(strategy_for("SPX"), ACCOUNT, date.today()),
        trade_id="history", status="CLOSED", opened_at=(OPENED - timedelta(seconds=1)).isoformat(),
    )

    async def backfill(*_args):
        db.upsert_trade(trade, path)
        return 1, 0

    state = checklist.PortfolioState(net_liq=50_000, open_positions=0, open_risk=0)
    monkeypatch.setattr(checklist.Settings, "from_env", lambda: SimpleNamespace(account_number=None))
    monkeypatch.setattr(checklist, "make_session", lambda _: object())
    monkeypatch.setattr(checklist, "get_account", AsyncMock(return_value=SimpleNamespace(account_number=ACCOUNT)))
    monkeypatch.setattr(checklist, "live_open_strategy_context", AsyncMock(return_value=(state, [], {}, {}, {})))
    monkeypatch.setattr(checklist, "backfill_index_0dte_history_trades", backfill)
    monkeypatch.setattr(checklist, "refresh_fee_evidence", AsyncMock(return_value=0))
    args = SimpleNamespace(account=None, quote_timeout=1, debug=False, index_0dte_backfill_days=7, no_dashboard=True)
    asyncio.run(checklist.sync_journal(args))
    assert db.get_trade("history", path).ivr_entry == 42.0


def test_stream_refresh_captures_new_positions_and_survives_failure(monkeypatch, caplog):
    strategy = strategy_for()
    capture_mock = AsyncMock(side_effect=[TimeoutError(), 1])
    monkeypatch.setattr(stream_alerts, "capture_entry_ivrs", capture_mock)
    monkeypatch.setattr(stream_alerts, "fetch_open_strategies", AsyncMock(return_value=([strategy], [])))

    async def refresh():
        reconnect = asyncio.Event()
        await asyncio.wait_for(stream_alerts._refresh_strategies(
            MagicMock(), MagicMock(), None, (), asyncio.Event(), reconnect,
            refresh_interval=0.01, source_account=ACCOUNT,
        ), timeout=2)
        return reconnect.is_set()

    with caplog.at_level("INFO", logger="stream_alerts"):
        assert asyncio.run(refresh())
        assert asyncio.run(refresh())
    assert capture_mock.await_args.args[1:] == ([strategy], ACCOUNT)
    assert "Entry IV rank capture failed: TimeoutError" in caplog.text
    assert "Recorded entry IV rank for 1 new position(s)." in caplog.text
