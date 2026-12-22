from __future__ import annotations

import asyncio
import json
from contextlib import closing
from dataclasses import asdict, replace
from datetime import date
from functools import partial
from http.client import HTTPConnection
from threading import Thread

import pytest

import tasty_checklist
from journal import db
from journal.models import AccountBalanceSnapshot, JournalTrade, NormalizedHistoryFill, TradeEvent, TradeMark
from tasty.dashboard_server import create_dashboard_server
from tasty.history_normalization import settlement_fill
from tasty.other_trades.api import VixContext, other_trades_api_payload, parse_legs, trade_facts
from tasty.other_trades.fees import FeeMatch, match_trade_fees
from tasty.vix import VixBar


@pytest.fixture
def trade():
    return JournalTrade(
        trade_id="fixture:1", opened_at="2026-01-05T15:00:00Z", closed_at="2026-01-07T18:00:00Z",
        symbol="SPY", strategy_type="long-call", expiration="2026-01-16", dte_at_entry=None,
        quantity=1, strikes="590C", entry_credit=None, exit_debit=None, max_risk=200.0,
        realised_pnl=50.0, pnl_pct_of_max=0.25, winner=True, status="CLOSED",
        notes="SPY history backfill; open order 100; close order 101",
        tags="[OTHER-TRADES] [HISTORY-BACKFILL] [TEST TAG]", source_account="fixture-account",
        net_opening_cashflow=-200.0, net_closing_cashflow=250.0, realised_pnl_source="FILL_RECONCILED",
        legs_json=json.dumps([{
            "underlying": "SPY", "expiration": "2026-01-16", "option_type": "call",
            "strike": 590, "quantity": 1, "multiplier": 100, "symbol": "SPY 260116C00590000",
        }]),
    )


@pytest.fixture
def fills(trade):
    opening = NormalizedHistoryFill(
        fill_id=None, raw_id=1, source_account=trade.source_account, order_id="100",
        executed_at=trade.opened_at, symbol="SPY   260116C00590000", underlying_symbol="SPY",
        expiration=trade.expiration, strike=590, option_type="call", quantity=1, price=2.0,
        gross_value=200, commission=1.0, clearing_fees=0.1, regulatory_fees=0.02,
        proprietary_index_option_fees=0.0, open_close="OPEN", side="BUY",
        action="Buy to Open", normalization_status="NORMALIZED",
    )
    return [
        opening,
        replace(
            opening, raw_id=2, order_id="101", executed_at="2026-01-07T13:00:00-05:00",
            price=2.5, gross_value=250, commission=0.0, open_close="CLOSE", side="SELL", action="Sell to Close",
        ),
    ]


def match(trade, fills, claimants=None):
    return match_trade_fees(
        [trade], {trade.trade_id: parse_legs(trade.legs_json)}, fills, claimants=claimants,
    ).get(trade.trade_id, FeeMatch())


def test_verified_fees_and_gross_vs_after_cost(trade, fills):
    verified = match(trade, fills)
    assert verified.status == "verified"
    assert verified.fills == tuple(fills)
    assert verified.fees == {
        "commission": 1.0, "clearing_fees": 0.2, "regulatory_fees": 0.04,
        "proprietary_index_option_fees": 0.0, "total": 1.24,
    }
    facts = trade_facts(trade, verified, 2, VixContext({}, date(2026, 1, 7)))
    assert facts["realised_pnl_source"] == "FILL_RECONCILED"
    assert (facts["gross_pnl"], facts["after_cost_pnl"]) == (50.0, 48.76)
    assert (facts["max_risk"], facts["r_multiple"], facts["return_on_risk_pct"]) == (200.0, 0.25, 25.0)
    assert (facts["hold_days"], facts["dte_at_entry"], facts["event_count"]) == (2, 11, 2)
    assert (facts["dte_at_close"], facts["pnl_per_day"], facts["pnl_pct_of_max"]) == (9, 25.0, 0.25)
    assert facts["tags"] == ["[OTHER-TRADES]", "[HISTORY-BACKFILL]", "[TEST TAG]"]


def test_exit_and_return_facts_fields(trade):
    vix = VixContext({}, date(2026, 1, 16))
    credit_trade = replace(
        trade,
        strategy_type="put-credit-spread",
        opening_side="CREDIT",
        entry_credit=1.50,
        entry_debit=None,
        max_profit=150.0,
        realised_pnl=75.0,
        pnl_pct_of_max=None,
        premium_capture=None,
        net_opening_cashflow=150.0,
        net_closing_cashflow=-75.0,
    )
    credit_facts = trade_facts(credit_trade, FeeMatch(), 0, vix)
    assert credit_facts["opening_side"] == "CREDIT"
    assert credit_facts["entry_credit"] == 1.50
    assert credit_facts["entry_debit"] is None
    assert credit_facts["max_profit"] == 150.0
    assert credit_facts["premium_capture"] == pytest.approx(0.5)
    assert credit_facts["pnl_pct_of_max"] == pytest.approx(0.5)
    assert credit_facts["dte_at_close"] == 9
    assert credit_facts["pnl_per_day"] == 37.5

    same_day = replace(credit_trade, closed_at="2026-01-05T19:00:00Z")
    same_day_facts = trade_facts(same_day, FeeMatch(), 0, vix)
    assert same_day_facts["hold_days"] == 0
    assert same_day_facts["pnl_per_day"] == 75.0

    debit_trade = replace(
        trade,
        opening_side="DEBIT",
        entry_debit=2.0,
        max_profit=300.0,
        realised_pnl=90.0,
        pnl_pct_of_max=None,
        premium_capture=None,
    )
    debit_facts = trade_facts(debit_trade, FeeMatch(), 0, vix)
    assert debit_facts["opening_side"] == "DEBIT"
    assert debit_facts["entry_debit"] == 2.0
    assert debit_facts["premium_capture"] is None
    assert debit_facts["pnl_pct_of_max"] == pytest.approx(0.3)

    open_trade = replace(credit_trade, status="OPEN", closed_at=None, realised_pnl=None, max_profit=0.0)
    open_facts = trade_facts(open_trade, FeeMatch(), 0, vix)
    assert open_facts["max_profit"] is None
    assert open_facts["dte_at_close"] is None
    assert open_facts["pnl_per_day"] is None
    assert open_facts["premium_capture"] is None


def test_risk_and_roll_facts_enrichment(trade, fills):
    vix = VixContext({}, date(2026, 1, 16))

    # Non-rolled trade with verified opening fill in EST (-05:00 -> 15 UTC)
    est_open = replace(fills[0], executed_at="2026-01-05T10:30:00-05:00")
    est_match = FeeMatch("verified", (est_open, fills[1]), {"total": 1.24})
    base_facts = trade_facts(trade, est_match, 0, vix, events=[], legs=parse_legs(trade.legs_json))
    assert base_facts["is_rolled"] is False
    assert base_facts["roll_count"] == 0
    assert base_facts["adjustment_pnl"] is None
    assert base_facts["entry_hour_utc"] == 15
    assert base_facts["directional_bias"] == "bullish"

    # Rolled trade with ROLL + ADJUSTMENT + CLOSE events (CLOSE P/L excluded from adjustment_pnl)
    events = [
        TradeEvent(1, trade.trade_id, "2026-01-06T16:00:00Z", "ROLL", realised_pnl=-25.0),
        TradeEvent(2, trade.trade_id, "2026-01-06T19:00:00Z", "ADJUSTMENT", realised_pnl=10.5),
        TradeEvent(3, trade.trade_id, "2026-01-07T18:00:00Z", "CLOSE", realised_pnl=80.0),
    ]
    rolled_facts = trade_facts(trade, FeeMatch(), len(events), vix, events=events)
    assert rolled_facts["is_rolled"] is True
    assert rolled_facts["roll_count"] == 2
    assert rolled_facts["adjustment_pnl"] == -14.5
    assert rolled_facts["adjustment_pnl_known_count"] == 2
    assert rolled_facts["entry_hour_utc"] == 15

    # Partial adjustment P/L coverage + tentative events ignored
    mixed_events = [
        TradeEvent(1, trade.trade_id, "2026-01-06T16:00:00Z", "ROLL", realised_pnl=-25.0),
        TradeEvent(2, trade.trade_id, "2026-01-06T17:00:00Z", "ADJUSTMENT", realised_pnl=None),
        TradeEvent(3, trade.trade_id, "2026-01-06T18:00:00Z", "POSSIBLE_ADJUSTMENT", realised_pnl=-99.0),
    ]
    mixed_facts = trade_facts(trade, FeeMatch(), len(mixed_events), vix, events=mixed_events)
    assert mixed_facts["is_rolled"] is True
    assert mixed_facts["roll_count"] == 2
    assert mixed_facts["adjustment_pnl"] == -25.0
    assert mixed_facts["adjustment_pnl_known_count"] == 1

    # Tentative adjustment tag/notes alone do not classify as confirmed roll
    tentative = replace(
        trade,
        tags="[OTHER-TRADES] [POSSIBLE-ADJUSTMENT]",
        notes="possible adjustment/roll detected during audit",
    )
    tentative_facts = trade_facts(
        tentative,
        FeeMatch(),
        1,
        vix,
        events=[TradeEvent(9, trade.trade_id, "2026-01-06T18:00:00Z", "POSSIBLE_ADJUSTMENT", realised_pnl=-10.0)],
    )
    assert tentative_facts["is_rolled"] is False
    assert tentative_facts["roll_count"] == 0
    assert tentative_facts["adjustment_pnl"] is None
    assert tentative_facts["adjustment_pnl_known_count"] == 0

    # Roll event with no realised_pnl keeps adjustment_pnl None
    no_pnl_roll = [TradeEvent(4, trade.trade_id, "2026-01-06T16:00:00Z", "ROLL", realised_pnl=None)]
    no_pnl_facts = trade_facts(trade, FeeMatch(), 1, vix, events=no_pnl_roll)
    assert no_pnl_facts["is_rolled"] is True
    assert no_pnl_facts["roll_count"] == 1
    assert no_pnl_facts["adjustment_pnl"] is None
    assert no_pnl_facts["adjustment_pnl_known_count"] == 0

    # Lifecycle tag detection without trade_events
    tagged = replace(trade, tags="[OTHER-TRADES] [ROLLED]", opened_at="2026-01-05")
    tagged_facts = trade_facts(tagged, FeeMatch(), 0, vix, events=[])
    assert tagged_facts["is_rolled"] is True
    assert tagged_facts["roll_count"] == 0
    assert tagged_facts["adjustment_pnl"] is None
    assert tagged_facts["entry_hour_utc"] is None  # date-only timestamp

    # Directional bias mapping by strategy and leg fallback
    assert trade_facts(replace(trade, strategy_type="put-credit-spread"), FeeMatch(), 0, vix)["directional_bias"] == "bullish"
    assert trade_facts(replace(trade, strategy_type="call-credit-spread"), FeeMatch(), 0, vix)["directional_bias"] == "bearish"
    assert trade_facts(replace(trade, strategy_type="long-put"), FeeMatch(), 0, vix)["directional_bias"] == "bearish"
    assert trade_facts(replace(trade, strategy_type="iron-condor"), FeeMatch(), 0, vix)["directional_bias"] == "neutral"
    assert trade_facts(replace(trade, strategy_type="short-strangle"), FeeMatch(), 0, vix)["directional_bias"] == "neutral"
    assert trade_facts(replace(trade, strategy_type="call-calendar"), FeeMatch(), 0, vix)["directional_bias"] == "neutral"
    assert trade_facts(replace(trade, strategy_type="put-calendar"), FeeMatch(), 0, vix)["directional_bias"] == "neutral"

    bull_call_legs = [
        {"option_type": "call", "strike": 500, "quantity": 1, "expiration": "2026-02-20"},
        {"option_type": "call", "strike": 505, "quantity": -1, "expiration": "2026-02-20"},
    ]
    bear_call_legs = [
        {"option_type": "call", "strike": 500, "quantity": -1, "expiration": "2026-02-20"},
        {"option_type": "call", "strike": 505, "quantity": 1, "expiration": "2026-02-20"},
    ]
    calendar_legs_a = [
        {"option_type": "call", "strike": 500, "quantity": -1, "expiration": "2026-02-20"},
        {"option_type": "call", "strike": 500, "quantity": 1, "expiration": "2026-03-20"},
    ]
    calendar_legs_b = list(reversed(calendar_legs_a))
    strangle_legs = [
        {"option_type": "put", "strike": 480, "quantity": -1, "expiration": "2026-02-20"},
        {"option_type": "call", "strike": 520, "quantity": -1, "expiration": "2026-02-20"},
    ]
    custom = replace(trade, strategy_type="custom-combo", legs_json="[]")
    assert trade_facts(custom, FeeMatch(), 0, vix, legs=bull_call_legs)["directional_bias"] == "bullish"
    assert trade_facts(custom, FeeMatch(), 0, vix, legs=bear_call_legs)["directional_bias"] == "bearish"
    assert trade_facts(custom, FeeMatch(), 0, vix, legs=calendar_legs_a)["directional_bias"] == "neutral"
    assert trade_facts(custom, FeeMatch(), 0, vix, legs=calendar_legs_b)["directional_bias"] == "neutral"
    assert trade_facts(custom, FeeMatch(), 0, vix, legs=strangle_legs)["directional_bias"] == "neutral"
    assert trade_facts(custom, FeeMatch(), 0, vix, legs=[])["directional_bias"] == "unknown"


@pytest.mark.parametrize("changes", [
    {"order_id": "unknown"}, {"source_account": "different"}, {"strike": 595},
    {"symbol": "OTHER 260116C00590000"}, {"quantity": 2}, {"side": "BUY"}, {"price": 3, "gross_value": 300},
    {"executed_at": "2026-01-07T17:00:00Z"}, {"normalization_status": "NON_TRADE"},
])
def test_inconsistent_close_fills_are_unmatched(trade, fills, changes):
    assert match(trade, [fills[0], replace(fills[1], **changes)]) == FeeMatch()


def test_unproven_provenance_and_duplicate_claims_are_unmatched(trade, fills):
    assert match(replace(trade, notes=""), fills) == FeeMatch()
    assert match(replace(trade, realised_pnl_source="MANUAL"), fills) == FeeMatch()
    assert match(trade, fills, [trade, replace(trade, trade_id="second")]) == FeeMatch()
    assert match(trade, [*fills, replace(fills[1], raw_id=3)]) == FeeMatch()


def test_split_orders_and_missing_fee_information(trade, fills):
    opening, closing = fills
    split = replace(
        trade, notes="SPY history backfill; open order 100+102; close order 101",
        legs_json=trade.legs_json.replace('"quantity": 1', '"quantity": 2'),
        realised_pnl=100.0, net_opening_cashflow=-400.0, net_closing_cashflow=500.0,
    )
    extra = replace(opening, raw_id=3, order_id="102", executed_at="2026-01-05T15:01:00Z")
    closed = replace(closing, quantity=2, gross_value=500)
    assert match(split, [opening, extra, closed]).status == "verified"
    assert match(split, [opening, closed]).status == "unmatched"

    incomplete = match(trade, [opening, replace(closing, commission=None)])
    facts = trade_facts(trade, incomplete, 0, VixContext({}, date(2026, 1, 7)))
    assert incomplete.status == "fees_incomplete" and len(incomplete.fills) == 2
    assert facts["gross_pnl"] == 50.0 and facts["after_cost_pnl"] is None
    assert not facts["coverage"]["fees_matched"]


def test_prior_close_and_hold_range_use_distinct_days(trade):
    history = {
        day: VixBar(day, None, high, low, close)
        for day, high, low, close in [
            (date(2026, 1, 2), 32, 9, 14),
            (date(2026, 1, 5), 27, 15, 25),
            (date(2026, 1, 7), 29, 14, 22),
            (date(2026, 1, 8), 40, 10, 31),
        ]
    }
    vix = VixContext(history, date(2026, 1, 8))
    context = vix.for_trade(trade)
    assert context == {
        "entry_vix_prior_close": 14, "entry_vix_date": "2026-01-02", "entry_vix_regime": "<15",
        "hold_vix_high": 29, "hold_vix_low": 14, "hold_vix_observations": 2,
    }
    assert vix.for_trade(replace(trade, opened_at="2026-01-02"))["entry_vix_prior_close"] is None
    assert vix.for_trade(replace(trade, opened_at="2026-01-15"))["entry_vix_prior_close"] is None
    active = replace(trade, closed_at=None, status="OPEN", realised_pnl=None, max_risk=0)
    facts = trade_facts(active, FeeMatch(), 0, vix)
    assert facts["hold_vix_high"] == 40 and facts["hold_days"] is None
    assert facts["gross_pnl"] is None and facts["r_multiple"] is None


@pytest.fixture
def dataset(tmp_path, trade, fills):
    path = tmp_path / "fixture.sqlite"
    db.upsert_trade(trade, path)
    db.upsert_trade(replace(
        trade, trade_id="unknown-pnl", notes="", realised_pnl=None, max_risk=None, legs_json="malformed",
    ), path)
    db.upsert_trade(replace(trade, trade_id="another-account", source_account="another-account"), path)
    db.add_trade_event(TradeEvent(None, trade.trade_id, "2026-01-07T19:00:00Z", "CLOSE"), path)
    db.add_trade_event(TradeEvent(
        None, trade.trade_id, "2026-01-06T19:00:00Z", "ADJUSTMENT", legs_opened=trade.legs_json,
    ), path)
    for fill in fills:
        db.upsert_normalized_history_fill(fill, path)
    for account, day, value in [
        (trade.source_account, "2026-01-07", 1050.0),
        (trade.source_account, "2026-01-05", 1000.0),
        ("another-account", "2026-01-06", 5000.0),
    ]:
        db.upsert_account_balance_snapshot(AccountBalanceSnapshot(account, day, value, f"{day}T20:00:00Z"), path)
    vix_path = tmp_path / "vix.csv"
    vix_path.write_text(
        "DATE,OPEN,HIGH,LOW,CLOSE\n01/02/2026,12,15,11,14\n01/05/2026,14,27,15,25\n",
        encoding="utf-8",
    )
    return path, vix_path


def test_trade_detail_and_account_coverage(dataset, trade):
    path, vix_path = dataset
    original = path.read_bytes()
    read = partial(other_trades_api_payload, path, trade.source_account, vix_history_path=vix_path)
    detail = read("trade", trade.trade_id)
    assert detail["legs"] == json.loads(trade.legs_json)
    assert [event["event_type"] for event in detail["events"]] == ["ADJUSTMENT", "CLOSE"]
    assert detail["events"][0]["legs_opened"] == detail["legs"]
    assert detail["notes"] == trade.notes and detail["tags"][0] == "[OTHER-TRADES]"
    assert [fill["order_id"] for fill in detail["matched_fills"]] == ["100", "101"]
    assert detail["matched_fills"][0]["fees"]["commission"] == 1.0
    assert detail["pnl_derivation"] == {
        "gross_source": "journal.realised_pnl", "journal_source": "FILL_RECONCILED",
        "opening_cashflow": -200, "closing_cashflow": 250, "after_cost_formula": "gross_pnl - fees.total",
    }
    assert read("trade", "unknown-pnl")["legs"] == []
    assert read("trade", "another-account") is None
    account = read("account")
    assert account["balance_scope"] == "single_account"
    assert [item["net_liquidating_value"] for item in account["snapshots"]] == [1000.0, 1050.0]
    assert account["coverage"] == {
        "known_pnl": {"covered": 1, "eligible": 2}, "fees_matched": {"covered": 1, "eligible": 1},
        "max_risk": {"covered": 1, "eligible": 2}, "entry_vix": {"covered": 2, "eligible": 2},
        "hold_vix": {"covered": 2, "eligible": 2},
    }
    assert other_trades_api_payload(path, None, "account", vix_history_path=vix_path)["snapshots"] == []
    assert path.read_bytes() == original


def test_absent_journal_stays_absent(tmp_path):
    path = tmp_path / "absent.sqlite"
    assert other_trades_api_payload(path, None, "facts") == {"trades": []}
    assert other_trades_api_payload(path, None, "trade", "absent") is None
    account = other_trades_api_payload(path, None, "account")
    assert account["balance_scope"] == "unavailable" and account["snapshots"] == []
    assert not path.exists()


@pytest.mark.parametrize("legacy", [False, True])
def test_other_trades_http_endpoints(tmp_path, dataset, trade, legacy):
    path, vix_path = dataset
    trade = replace(trade, ivr_entry=24.0, underlying_price_entry=590.5, underlying_price_exit=595.0)
    mark = TradeMark(trade.trade_id, "2026-01-06", "2026-01-06T21:00:00+00:00", 592.0, 180.0, -20.0, -0.1, 10, None, "monitor")
    if legacy:
        db.upsert_trade(trade, path)
        with closing(db.connect(path)) as conn, conn:
            conn.execute("DROP TABLE trade_marks")
    else:
        db.upsert_trade(replace(trade, status="OPEN"), path)
        db.upsert_trade_mark(mark, path)
        db.upsert_trade(trade, path)
    original = path.read_bytes()
    calls = []

    def read(resource, trade_id):
        calls.append((resource, trade_id))
        return other_trades_api_payload(path, trade.source_account, resource, trade_id, vix_history_path=vix_path)

    server = create_dashboard_server(
        tmp_path / "fixture.html", tmp_path / "unused", port=0, other_trades_data=read,
    )
    thread = Thread(target=server.serve_forever)
    thread.start()

    def get(route, token=None):
        with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as conn:
            headers = {} if token is None else {"X-Dashboard-Token": token}
            conn.request("GET", f"/api/other/{route}", headers=headers)
            response = conn.getresponse()
            assert response.getheader("Content-Type").startswith("application/json")
            assert response.getheader("Cache-Control") == "no-store"
            return response.status, json.loads(response.read())

    try:
        for route in ("facts", "trades/fixture%3A1", "account"):
            assert get(route)[0] == get(route, "wrong")[0] == 403
        assert calls == []
        status, facts = get("facts", server.upload_token)
        assert status == 200 and [item["trade_id"] for item in facts["trades"]] == ["fixture:1", "unknown-pnl"]
        assert facts["trades"][0]["after_cost_pnl"] == 48.76
        assert facts["trades"][0]["is_rolled"] is True
        assert facts["trades"][0]["roll_count"] == 1
        assert facts["trades"][0]["adjustment_pnl"] is None
        assert facts["trades"][0]["entry_hour_utc"] == 15
        assert facts["trades"][0]["directional_bias"] == "bullish"
        status, detail = get("trades/fixture%3A1", server.upload_token)
        assert status == 200 and detail["trade_id"] == trade.trade_id and detail["event_count"] == 2
        assert (detail["ivr_entry"], detail["underlying_price_entry"], detail["underlying_price_exit"]) == (24.0, 590.5, 595.0)
        assert detail["excursion"] == (
            {"mae": None, "mfe": None, "mark_count": 0} if legacy
            else {"mae": -20.0, "mfe": -20.0, "mark_count": 1}
        )
        assert detail["marks"] == ([] if legacy else [asdict(mark)])
        assert path.read_bytes() == original
        assert get("trades/absent", server.upload_token) == (404, {"error": "Trade not found."})
        assert get("trades/another-account", server.upload_token)[0] == 404
        status, account = get("account", server.upload_token)
        assert status == 200 and len(account["snapshots"]) == 2
        assert account["coverage"]["fees_matched"]["covered"] == 1
        assert get("missing", server.upload_token)[0] == 404
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def synced(trade):
    """A trade tracked by live sync, which records no broker order references."""
    return replace(trade, notes="", tags="[REVIEW]")


def settlement(fill, raw_id, sub_type, gross=0.0, fee=None, quantity=1, executed_at="2026-01-07T18:00:00Z"):
    row = replace(
        fill, raw_id=raw_id, order_id=None, executed_at=executed_at, price=None, quantity=None, side=None,
        gross_value=gross, net_value=gross - (fee or 0.0), commission=None, clearing_fees=None if fee is None else -fee,
        regulatory_fees=None, proprietary_index_option_fees=None, open_close=None, action=sub_type,
        transaction_type="Receive Deliver", transaction_sub_type=sub_type, normalization_status="NON_TRADE",
    )
    return settlement_fill(row, json.dumps({"quantity": str(quantity)}))


def test_live_synced_trade_is_matched_by_contract_inventory(synced, fills):
    verified = match(synced, fills)
    assert verified.status == "verified" and verified.fees["total"] == 1.24
    # Sync stamps a date-only opening when it first sees the trade, which can be after the fill.
    assert match(replace(synced, opened_at="2026-01-06"), fills).status == "verified"
    assert match(replace(synced, opened_at="2026-01-04"), fills) == FeeMatch()
    assert match(replace(synced, opened_at="2026-01-05T15:00:09Z"), fills) == FeeMatch()
    assert match(replace(synced, realised_pnl=51.0), fills) == FeeMatch()
    assert match(replace(synced, realised_pnl_source="MANUAL"), fills) == FeeMatch()
    assert match(synced, fills[1:]) == FeeMatch()


def test_inferred_match_uses_only_the_round_trip_that_ended_at_the_close(synced, fills):
    earlier = [
        replace(fills[0], raw_id=11, order_id="90", executed_at="2026-01-02T15:00:00Z"),
        replace(fills[1], raw_id=12, order_id="91", executed_at="2026-01-02T18:00:00Z"),
    ]
    later = [replace(fills[0], raw_id=13, order_id="110", executed_at="2026-01-08T15:00:00Z")]
    assert match(synced, [*earlier, *fills, *later]).fills == tuple(fills)


def test_inferred_match_needs_a_single_owner(synced, trade, fills):
    twin = replace(synced, trade_id="twin")
    assert match(synced, fills, [synced, twin]) == FeeMatch()
    recorded = replace(trade, trade_id="recorded")
    assert match(synced, fills, [synced, recorded]) == FeeMatch()
    assert match(recorded, fills, [synced, recorded]).status == "verified"


def test_rolled_order_charges_each_trade_only_its_own_fills(synced, fills):
    next_open = replace(
        fills[0], raw_id=3, order_id="101", executed_at=fills[1].executed_at, symbol="SPY   260116C00600000",
        strike=600, price=1.0, gross_value=100, commission=7.0,
    )
    next_close = replace(
        next_open, raw_id=4, order_id="102", executed_at="2026-01-09T18:00:00Z", price=1.5, gross_value=150,
        commission=0.0, open_close="CLOSE", side="SELL",
    )
    following = replace(
        synced, trade_id="next", opened_at=synced.closed_at, closed_at="2026-01-09T18:00:00Z",
        net_opening_cashflow=-100.0, net_closing_cashflow=150.0,
        legs_json=synced.legs_json.replace("590", "600"),
    )
    rows, both = [*fills, next_open, next_close], [synced, following]
    assert match(synced, rows, both).fees["commission"] == 1.0
    assert match(following, rows, both).fees["commission"] == 7.0
    # A second closing leg that this trade does not hold is not a roll.
    assert match(synced, [*fills, replace(next_close, order_id="101")]) == FeeMatch()


@pytest.mark.parametrize("tracked", [True, False])
def test_expiry_and_cash_settlement_complete_the_close(trade, fills, tracked):
    opening = fills[0]
    notes = "" if tracked else "SPY history backfill; open order 100; close order expiration-SPY   260116C00590000"
    tags = "[REVIEW]" if tracked else trade.tags
    expired = replace(
        trade, status="EXPIRED", realised_pnl_source="EXPIRED", notes=notes, tags=tags,
        realised_pnl=-200.0, net_closing_cashflow=0.0,
    )
    result = match(expired, [opening, settlement(opening, 5, "Expiration")])
    assert result.status == "verified" and result.fees["total"] == 1.12
    assert match(expired, [opening]) == FeeMatch()
    assert match(expired, [opening, settlement(opening, 5, "Expiration", quantity=2)]) == FeeMatch()

    settled = replace(expired, status="CLOSED", realised_pnl_source="CASH_SETTLED", realised_pnl=50.0, net_closing_cashflow=250.0)
    cash = settlement(opening, 5, "Cash Settled Exercise", gross=250.0, fee=5.0)
    removal = settlement(opening, 6, "Exercise")
    result = match(settled, [opening, cash, removal])
    assert result.status == "verified" and result.fees["clearing_fees"] == 5.1 and result.fees["total"] == 6.12
    assert match(settled, [opening, cash]) == FeeMatch()
    assert match(settled, [opening, removal]) == FeeMatch()
    assert match(settled, [opening, replace(cash, net_value=240.0), removal]) == FeeMatch()
    assert match(settled, [opening, cash, settlement(opening, 6, "Assignment")]) == FeeMatch()


def test_fee_evidence_refresh_feeds_the_dashboard(tmp_path, monkeypatch, synced):
    path = tmp_path / "journal.sqlite"
    expired = replace(
        synced, status="EXPIRED", realised_pnl_source="EXPIRED", realised_pnl=-200.0, net_closing_cashflow=0.0,
    )
    db.upsert_trade(expired, path)
    contract = {"symbol": "SPY   260116C00590000", "underlying-symbol": "SPY", "instrument-type": "Equity Option"}
    opening = {
        **contract, "id": 1, "order-id": 100, "transaction-type": "Trade", "transaction-sub-type": "Buy to Open",
        "action": "Buy to Open", "executed-at": synced.opened_at, "quantity": "1", "price": "2.0",
        "value": "-200.0", "net-value": "-201.12", "commission": "-1.0", "clearing-fees": "-0.1",
        "regulatory-fees": "-0.02", "proprietary-index-option-fees": "0.0",
    }
    expiry = {
        **contract, "id": 2, "transaction-type": "Receive Deliver", "transaction-sub-type": "Expiration",
        "executed-at": synced.closed_at, "quantity": "1", "value": "0.0", "net-value": "0.0",
    }
    payloads = [opening, expiry]

    async def history(*_args):
        return [{"raw": payload, "page_offset": 0} for payload in payloads]

    monkeypatch.setattr(tasty_checklist, "DB_PATH", path)
    monkeypatch.setattr(tasty_checklist, "fetch_account_history", history)

    def refresh():
        return asyncio.run(tasty_checklist.refresh_fee_evidence(None, None, synced.source_account, 365))

    def fact():
        payload = other_trades_api_payload(path, None, "facts", vix_history_path=tmp_path / "absent.csv")
        return payload["trades"][0]

    assert fact()["fee_match_status"] == "unmatched"
    assert (refresh(), refresh()) == (2, 0)
    assert (fact()["fee_match_status"], fact()["after_cost_pnl"]) == ("verified", -201.12)
    # The broker revises a stored transaction: count the new version once.
    payloads[0] = {**opening, "regulatory-fees": "-0.03", "net-value": "-201.13"}
    assert refresh() == 1
    assert (fact()["fee_match_status"], fact()["after_cost_pnl"]) == ("verified", -201.13)


def test_csv_reconciled_trade_must_open_with_its_recorded_orders(trade, fills):
    reconciled = replace(
        trade, realised_pnl_source="CSV_RECONCILED", tags="[OTHER-TRADES] [HISTORY-BACKFILL] [CSV-RECONCILE]",
        notes="SPY history from tastytrade CSV export (fixture); open orders 100; realised P/L = broker cash",
    )
    assert match(reconciled, fills).status == "verified"
    assert match(replace(reconciled, notes=reconciled.notes.replace("100", "999")), fills) == FeeMatch()
    assert match(replace(reconciled, notes="SPY history from tastytrade CSV export"), fills) == FeeMatch()


def test_recorded_roll_gives_each_side_of_the_order_one_owner(trade, fills):
    next_open = replace(
        fills[0], raw_id=3, order_id="101", executed_at=fills[1].executed_at, symbol="SPY   260116C00600000",
        strike=600, price=1.0, gross_value=100, commission=7.0,
    )
    next_close = replace(
        next_open, raw_id=4, order_id="102", executed_at="2026-01-09T18:00:00Z", price=1.5, gross_value=150,
        commission=0.0, open_close="CLOSE", side="SELL",
    )
    following = replace(
        trade, trade_id="next", opened_at=trade.closed_at, closed_at="2026-01-09T18:00:00Z",
        notes="SPY history backfill; open order 101; close order 102",
        net_opening_cashflow=-100.0, net_closing_cashflow=150.0, legs_json=trade.legs_json.replace("590", "600"),
    )
    rows, both = [*fills, next_open, next_close], [trade, following]
    assert match(trade, rows, both).fees["commission"] == 1.0
    assert match(following, rows, both).fees["commission"] == 7.0
    assert match(following, rows, [*both, replace(following, trade_id="twin")]) == FeeMatch()

    legs = parse_legs(trade.legs_json) + parse_legs(following.legs_json)
    lifecycle = replace(
        trade, trade_id="lifecycle", closed_at=following.closed_at, realised_pnl=100.0,
        net_opening_cashflow=-200.0, net_closing_cashflow=300.0, legs_json=json.dumps(legs),
        tags="[OTHER-TRADES] [HISTORY-BACKFILL] [MULTI-ORDER-LIFECYCLE]",
        notes="SPY history lifecycle; orders 100+101+102; lifecycle component close times: x",
    )
    result = match(lifecycle, rows)
    assert result.status == "verified" and result.fees["commission"] == 8.0
    assert match(replace(lifecycle, realised_pnl=99.0), rows) == FeeMatch()
    assert match(lifecycle, rows[:-1]) == FeeMatch()
    assert match(lifecycle, rows, [lifecycle, trade]) == FeeMatch()
