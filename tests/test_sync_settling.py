import asyncio
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import tasty_checklist as checklist
from journal import db

ACCOUNT = "fixture"
EXPIRY = date(2026, 12, 31)
OPENED = datetime(2026, 12, 31, 16, 25, tzinfo=timezone.utc)
AFTER_EXPIRY = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)
KEY = ("XSP", EXPIRY)
BUTTERFLY = {727: 1, 725: -2, 723: 1}
REMAINING = {725: -2, 723: 1}
PRICES = {727: 2.88, 725: 1.61, 723: 0.81}


def strategies(legs, underlying="XSP", expiration=EXPIRY):
    return checklist.group_open_strategies([
        checklist.PositionLeg(
            symbol=f"{underlying:<6}{expiration:%y%m%d}P{strike:05d}000", underlying=underlying, expiration=expiration,
            option_type="put", strike=strike, quantity=quantity, average_open_price=PRICES[strike], created_at=OPENED,
        )
        for strike, quantity in legs.items()
    ])


def record(strike, kind, subtype, when="2026-12-31T22:00:00Z", quantity=1, value="0.0", price=None):
    return {"raw": {
        "id": f"{strike}-{subtype}", "order-id": None if kind == "Receive Deliver" else f"order-{subtype}",
        "transaction-type": kind, "transaction-sub-type": subtype,
        "action": subtype if kind == "Trade" else None, "symbol": f"XSP   261231P{strike:05d}000",
        "underlying-symbol": "XSP", "instrument-type": "Equity Option", "executed-at": when,
        "quantity": str(quantity), "value": value, "net-value": value, "price": price,
    }}


OPENING = [
    record(strike, "Trade", "Buy to Open" if quantity > 0 else "Sell to Open", OPENED.isoformat(), abs(quantity),
           price=str(PRICES[strike]))
    for strike, quantity in BUTTERFLY.items()
]
EXERCISED = [record(727, "Receive Deliver", "Cash Settled Exercise", value="44.0", price="727.0"),
             record(727, "Receive Deliver", "Exercise")]
EXPIRED = [record(725, "Receive Deliver", "Expiration", quantity=2), record(723, "Receive Deliver", "Expiration")]
CLOSED_727 = [record(727, "Trade", "Sell to Close", "2026-12-31T19:00:00Z", price="1.00")]


@pytest.fixture
def history(monkeypatch):
    mock = AsyncMock(return_value=[])
    monkeypatch.setattr(checklist, "fetch_account_history", mock)
    return mock


def butterfly_trade():
    strategy, = strategies(BUTTERFLY)
    return checklist.journal_trade_from_strategy(strategy, ACCOUNT, EXPIRY)


def settling(live, trades=(), now=AFTER_EXPIRY):
    return asyncio.run(checklist.settling_expiries(object(), object(), live, list(trades), now))


@pytest.mark.parametrize("legs, tracked, records, expected", [
    (REMAINING, True, EXERCISED, {KEY}),
    (REMAINING, False, EXERCISED, {KEY}),
    (BUTTERFLY, True, EXERCISED, {KEY}),
    (REMAINING, True, [], {KEY}),
    ({**BUTTERFLY, 725: -1}, True, [], {KEY}),
    (BUTTERFLY, True, [], set()),
    (BUTTERFLY, False, OPENING, set()),
    (REMAINING, True, CLOSED_727, set()),
    (BUTTERFLY, True, [record(727, "Receive Deliver", "Assignment", "2026-12-30T22:00:00Z")], set()),
])
def test_only_partly_removed_expired_positions_are_settling(history, legs, tracked, records, expected):
    history.return_value = records
    assert settling(strategies(legs), [butterfly_trade()] if tracked else []) == expected


def test_history_failure_holds_expired_positions(history):
    history.side_effect = TimeoutError
    assert settling(strategies(BUTTERFLY), [butterfly_trade()]) == {KEY}


@pytest.mark.parametrize("now, expired", [
    (datetime(2026, 12, 31, 20, 59, tzinfo=timezone.utc), False),
    (datetime(2026, 12, 31, 21, 0, tzinfo=timezone.utc), True),
    (datetime(2027, 1, 1, 3, 0, tzinfo=timezone.utc), True),
])
def test_unexpired_positions_are_never_checked(history, now, expired):
    history.return_value = EXERCISED
    assert settling(strategies(REMAINING), now=now) == ({KEY} if expired else set())
    assert history.await_count == int(expired)


@pytest.fixture
def sync(tmp_path, monkeypatch, history):
    path = tmp_path / "fixture.sqlite"
    db.init_db(path)
    monkeypatch.setattr(checklist, "DB_PATH", path)
    monkeypatch.setattr(checklist.Settings, "from_env", lambda: SimpleNamespace(account_number=None))
    monkeypatch.setattr(checklist, "make_session", lambda _: object())
    monkeypatch.setattr(checklist, "get_account", AsyncMock(return_value=SimpleNamespace(account_number=ACCOUNT)))
    monkeypatch.setattr(checklist, "collect_ivrs", AsyncMock(return_value={}))
    monkeypatch.setattr(checklist, "fetch_recent_closing_fills", AsyncMock(return_value=[]))
    monkeypatch.setattr(checklist, "refresh_fee_evidence", AsyncMock(return_value=0))
    state = checklist.PortfolioState(net_liq=50_000, open_positions=1, open_risk=47)

    def run(live, records):
        history.return_value = records
        monkeypatch.setattr(checklist, "live_open_strategy_context", AsyncMock(return_value=(state, live, {}, {}, {})))
        args = SimpleNamespace(
            account=None, quote_timeout=1, debug=False, index_0dte_backfill_days=0,
            other_history_backfill_days=30, no_dashboard=True,
        )
        run.message = asyncio.run(checklist.sync_journal(args)).message
        return db.list_trades({"limit": 100}, path)

    run.path = path
    return run


def test_sync_leaves_half_settled_trade_alone_then_closes_it(sync, capsys):
    trade = butterfly_trade()
    db.upsert_trade(trade, sync.path)
    later = EXPIRY + timedelta(days=3650)
    other = strategies({727: 1, 723: -1}, "ABC", later)

    rows = {row.trade_id: row for row in sync(strategies(REMAINING) + other, OPENING + EXERCISED)}
    assert rows.pop(trade.trade_id) == trade
    assert [(row.symbol, row.status) for row in rows.values()] == [("ABC", "OPEN")]
    assert db.list_trade_events(trade.trade_id, sync.path) == []
    assert "XSP 2026-12-31 still settling" in capsys.readouterr().out
    assert "XSP 2026-12-31 still settling" in sync.message

    rows = {row.trade_id: row for row in sync(other, OPENING + EXERCISED + EXPIRED)}
    closed = rows.pop(trade.trade_id)
    assert (closed.status, closed.realised_pnl, closed.realised_pnl_source) == ("CLOSED", -3.0, "CASH_SETTLED")
    assert [row.symbol for row in rows.values()] == ["ABC"]
    assert "still settling" not in capsys.readouterr().out


def test_sync_does_not_create_a_row_from_leftover_legs(sync):
    assert sync(strategies(REMAINING), OPENING + EXERCISED) == []
    row, = sync([], OPENING + EXERCISED + EXPIRED)
    assert (row.strategy_type, row.status, row.realised_pnl) == ("long-put-butterfly", "CLOSED", -3.0)
