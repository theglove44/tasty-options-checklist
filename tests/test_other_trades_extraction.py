"""Deterministic parity and unit tests for the extracted tasty.other_trades package."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
import json
from pathlib import Path
import tomllib

import pytest

from journal.models import AccountBalanceSnapshot, JournalTrade
import tasty_checklist as checklist_module
import tasty.other_trades as other_trades_pkg
from tasty.other_trades import (
    INDEX_0DTE_DASHBOARD_STRATEGIES,
    OTHER_HISTORY_COMPONENT_TIMES_NOTE,
    OTHER_HISTORY_LIFECYCLE_TAG,
    OTHER_PERFORMANCE_COMPACT_MIN_TRADES,
    OTHER_PERFORMANCE_DTE_ORDER,
    OTHER_PERFORMANCE_GROUP_LABELS,
    OTHER_PERFORMANCE_INSIGHT_MIN_TRADES,
    OTHER_PERFORMANCE_WEEKDAYS,
    OTHER_TRADES_EXCLUDED_ROOTS,
    PERFORMANCE_ALL_FILTER_GROUPS,
    PERFORMANCE_FILTER_KEYS,
    ZeroDteCalendar,
    ZeroDteCalendarDay,
    breakeven_win_rate,
    build_other_trades_calendar,
    build_other_trades_performance_report,
    compact_strategy_payload,
    dashboard_account_for_rows,
    deduplicate_closed_other_trades,
    exact_closed_trade_signature,
    filter_performance_rows,
    format_dollars,
    format_money,
    format_percent,
    format_profit_factor,
    history_close_time_key,
    history_trade_quality,
    is_other_trades_dashboard_row,
    is_replaced_lifecycle_component,
    journal_leg_contract_keys,
    lifecycle_component_close_times,
    month_end,
    normalize_performance_filters,
    other_trade_has_undefined_risk,
    other_trades_close_monthly_net,
    other_trades_monthly_activity,
    other_trades_monthly_net,
    other_trades_performance_payload,
    other_trades_rows,
    performance_block_payload,
    performance_filter_options,
    performance_group_label,
    performance_group_payload,
    performance_insights,
    performance_loss_severity_payload,
    performance_months_payload,
    performance_period_payload,
    performance_plan_adherence_payload,
    performance_yoy_bridge,
    shift_dashboard_month,
    trade_close_vix,
    trade_entry_vix,
    verified_lifecycle_components,
)
from tasty.vix import VixBar


def _make_trade(
    trade_id: str,
    symbol: str = "SPY",
    strategy_type: str = "put-credit-spread",
    opened_at: str = "2026-04-01T14:00:00+00:00",
    closed_at: str | None = "2026-04-10T15:00:00+00:00",
    expiration: str = "2026-05-15",
    dte_at_entry: int | None = 44,
    quantity: int = 1,
    strikes: str = "500/495P",
    realised_pnl: float | None = 100.0,
    max_risk: float | None = 400.0,
    status: str = "CLOSED",
    source_account: str | None = "ACCT1",
    tags: str = "",
    notes: str = "",
    legs_json: str = "[]",
    opening_side: str | None = "CREDIT",
    entry_credit: float | None = 1.0,
    entry_debit: float | None = None,
    exit_debit: float | None = 0.0,
    net_opening_cashflow: float | None = None,
    net_closing_cashflow: float | None = None,
    premium_capture: float | None = None,
) -> JournalTrade:
    return JournalTrade(
        trade_id=trade_id,
        opened_at=opened_at,
        closed_at=closed_at,
        symbol=symbol,
        strategy_type=strategy_type,
        expiration=expiration,
        dte_at_entry=dte_at_entry,
        quantity=quantity,
        strikes=strikes,
        entry_credit=entry_credit,
        entry_debit=entry_debit,
        exit_debit=exit_debit,
        max_risk=max_risk,
        realised_pnl=realised_pnl,
        pnl_pct_of_max=(realised_pnl / max_risk) if (realised_pnl is not None and max_risk) else None,
        winner=realised_pnl is not None and realised_pnl > 0,
        status=status,
        source_account=source_account,
        tags=tags,
        notes=notes,
        legs_json=legs_json,
        opening_side=opening_side,
        net_opening_cashflow=net_opening_cashflow,
        net_closing_cashflow=net_closing_cashflow,
        premium_capture=premium_capture,
    )


def _vix_bar(day: date, close: float) -> VixBar:
    return VixBar(day=day, open=close, high=close + 1.0, low=max(close - 1.0, 1.0), close=close)


def test_pyproject_includes_tasty_other_trades_package():
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    packages = pyproject["tool"]["setuptools"]["packages"]
    assert "tasty.other_trades" in packages


def test_backwards_compatible_reexports_from_tasty_checklist():
    expected_symbols = [
        "INDEX_0DTE_DASHBOARD_STRATEGIES",
        "OTHER_HISTORY_COMPONENT_TIMES_NOTE",
        "OTHER_HISTORY_LIFECYCLE_TAG",
        "OTHER_PERFORMANCE_COMPACT_MIN_TRADES",
        "OTHER_PERFORMANCE_DTE_ORDER",
        "OTHER_PERFORMANCE_GROUP_LABELS",
        "OTHER_PERFORMANCE_INSIGHT_MIN_TRADES",
        "OTHER_PERFORMANCE_WEEKDAYS",
        "OTHER_TRADES_EXCLUDED_ROOTS",
        "PERFORMANCE_ALL_FILTER_GROUPS",
        "PERFORMANCE_FILTER_KEYS",
        "ZeroDteCalendar",
        "ZeroDteCalendarDay",
        "breakeven_win_rate",
        "build_other_trades_calendar",
        "build_other_trades_performance_report",
        "compact_strategy_payload",
        "dashboard_account_for_rows",
        "deduplicate_closed_other_trades",
        "exact_closed_trade_signature",
        "filter_performance_rows",
        "format_dollars",
        "format_money",
        "format_percent",
        "format_profit_factor",
        "history_close_time_key",
        "history_trade_quality",
        "is_other_trades_dashboard_row",
        "is_replaced_lifecycle_component",
        "journal_leg_contract_keys",
        "lifecycle_component_close_times",
        "month_end",
        "normalize_performance_filters",
        "other_trade_has_undefined_risk",
        "other_trades_close_monthly_net",
        "other_trades_monthly_activity",
        "other_trades_monthly_net",
        "other_trades_performance_payload",
        "other_trades_rows",
        "performance_block_payload",
        "performance_filter_options",
        "performance_group_label",
        "performance_group_payload",
        "performance_insights",
        "performance_loss_severity_payload",
        "performance_months_payload",
        "performance_period_payload",
        "performance_plan_adherence_payload",
        "performance_yoy_bridge",
        "shift_dashboard_month",
        "trade_close_vix",
        "trade_entry_vix",
        "verified_lifecycle_components",
    ]
    for name in expected_symbols:
        assert hasattr(checklist_module, name), f"Missing re-export {name} on tasty_checklist"
        assert getattr(checklist_module, name) is getattr(other_trades_pkg, name), (
            f"tasty_checklist.{name} is not identical to tasty.other_trades.{name}"
        )


def test_other_trades_rows_eligibility_account_filter_and_ordering():
    two_legs = json.dumps([{"strike": 5000}, {"strike": 4995}])
    four_legs = json.dumps([{"strike": 5000}, {"strike": 4995}, {"strike": 5100}, {"strike": 5105}])

    spx_0dte_spread = _make_trade(
        "spx-0dte",
        symbol="SPX",
        opened_at="2026-04-02T14:00:00+00:00",
        expiration="2026-04-02",
        dte_at_entry=0,
        legs_json=two_legs,
    )
    rutw_0dte_spread = _make_trade(
        "rutw-0dte",
        symbol="RUTW",
        opened_at="2026-04-02T14:05:00+00:00",
        expiration="2026-04-02",
        dte_at_entry=0,
        legs_json=two_legs,
    )
    spx_0dte_ic = _make_trade(
        "spx-0dte-ic",
        symbol="SPX",
        strategy_type="iron-condor",
        opened_at="2026-04-02T14:10:00+00:00",
        expiration="2026-04-02",
        dte_at_entry=0,
        legs_json=four_legs,
    )
    xsp_0dte_spread = _make_trade(
        "xsp-0dte",
        symbol="XSP",
        opened_at="2026-04-01T14:00:00+00:00",
        expiration="2026-04-01",
        dte_at_entry=0,
        legs_json=two_legs,
    )
    spx_multiday = _make_trade(
        "spx-multi",
        symbol="SPXW",
        opened_at="2026-04-03T14:00:00+00:00",
        expiration="2026-04-17",
        dte_at_entry=14,
        legs_json=two_legs,
    )
    other_acct = _make_trade(
        "qqq-acct2",
        symbol="QQQ",
        opened_at="2026-04-01T13:00:00+00:00",
        source_account="ACCT2",
    )

    all_rows = other_trades_rows([spx_multiday, spx_0dte_spread, rutw_0dte_spread, spx_0dte_ic, xsp_0dte_spread, other_acct])
    assert [row.trade_id for row in all_rows] == ["qqq-acct2", "xsp-0dte", "spx-0dte-ic", "spx-multi"]
    assert all_rows == checklist_module.other_trades_rows(
        [spx_multiday, spx_0dte_spread, rutw_0dte_spread, spx_0dte_ic, xsp_0dte_spread, other_acct]
    )

    acct1_rows = other_trades_rows(
        [spx_multiday, spx_0dte_spread, spx_0dte_ic, xsp_0dte_spread, other_acct],
        account="ACCT1",
    )
    assert [row.trade_id for row in acct1_rows] == ["xsp-0dte", "spx-0dte-ic", "spx-multi"]
    assert dashboard_account_for_rows(acct1_rows, None) == "ACCT1"
    assert dashboard_account_for_rows(all_rows, None) is None
    assert dashboard_account_for_rows(all_rows, "ACCT2") == "ACCT2"


def test_deduplicate_closed_other_trades_prefers_higher_quality_and_preserves_open():
    low_quality = _make_trade(
        "dup-1",
        symbol="SPXW",
        opened_at="2026-04-01",
        closed_at="2026-04-10T15:00:00+00:00",
        realised_pnl=150.0,
        max_risk=None,
        tags="",
    )
    high_quality = _make_trade(
        "dup-2",
        symbol="SPX",
        opened_at="2026-04-01T14:30:00+00:00",
        closed_at="2026-04-10T15:00:00+00:00",
        realised_pnl=150.0,
        max_risk=350.0,
        net_opening_cashflow=150.0,
        net_closing_cashflow=0.0,
        premium_capture=1.0,
        tags="[HISTORY-BACKFILL]",
    )
    open_row_a = _make_trade("open-a", closed_at=None, realised_pnl=None, status="OPEN")
    open_row_b = _make_trade("open-b", closed_at=None, realised_pnl=None, status="OPEN")

    assert exact_closed_trade_signature(low_quality) == exact_closed_trade_signature(high_quality)
    assert history_trade_quality(high_quality) > history_trade_quality(low_quality)

    deduped = deduplicate_closed_other_trades([low_quality, open_row_a, high_quality, open_row_b])
    assert [row.trade_id for row in deduped] == ["dup-2", "open-a", "open-b"]


def test_other_trades_rows_lifecycle_replacement_unverified_and_standalone():
    leg_a = {"underlying": "IWM", "expiration": "2026-05-15", "option_type": "put", "strike": 200.0, "quantity": -1}
    leg_b = {"underlying": "IWM", "expiration": "2026-05-15", "option_type": "put", "strike": 195.0, "quantity": 1}
    leg_c = {"underlying": "IWM", "expiration": "2026-06-19", "option_type": "put", "strike": 198.0, "quantity": -1}
    leg_d = {"underlying": "IWM", "expiration": "2026-06-19", "option_type": "put", "strike": 193.0, "quantity": 1}

    comp1 = _make_trade(
        "comp-1",
        symbol="IWM",
        opened_at="2026-04-01T14:00:00+00:00",
        closed_at="2026-04-10T15:00:00+00:00",
        realised_pnl=-120.0,
        legs_json=json.dumps([leg_a, leg_b]),
    )
    comp2 = _make_trade(
        "comp-2",
        symbol="IWM",
        opened_at="2026-04-10T15:00:05+00:00",
        closed_at="2026-04-20T16:00:00+00:00",
        realised_pnl=185.0,
        legs_json=json.dumps([leg_c, leg_d]),
    )
    verified_lifecycle = _make_trade(
        "life-verified",
        symbol="IWM",
        opened_at="2026-04-01T14:00:00+00:00",
        closed_at="2026-04-20T16:00:00+00:00",
        realised_pnl=65.0,
        tags=f"[HISTORY-BACKFILL] {OTHER_HISTORY_LIFECYCLE_TAG}",
        notes=f"{OTHER_HISTORY_COMPONENT_TIMES_NOTE} 2026-04-10T15:00:00+00:00,2026-04-20T16:00:00+00:00;",
        legs_json=json.dumps([leg_a, leg_b, leg_c, leg_d]),
    )

    assert lifecycle_component_close_times(verified_lifecycle) == {
        "2026-04-10T15:00:00+00:00",
        "2026-04-20T16:00:00+00:00",
    }
    assert is_replaced_lifecycle_component(comp1, verified_lifecycle)
    assert is_replaced_lifecycle_component(comp2, verified_lifecycle)
    assert [c.trade_id for c in verified_lifecycle_components(verified_lifecycle, [comp1, comp2, verified_lifecycle])] == [
        "comp-1",
        "comp-2",
    ]
    assert [row.trade_id for row in other_trades_rows([comp1, comp2, verified_lifecycle])] == ["life-verified"]

    # Unverified lifecycle (P/L mismatch) is suppressed while components remain.
    unverified_lifecycle = replace(verified_lifecycle, trade_id="life-bad", realised_pnl=99.0)
    assert [row.trade_id for row in other_trades_rows([comp1, comp2, unverified_lifecycle])] == ["comp-1", "comp-2"]

    # Standalone lifecycle with no components present is shown as-is.
    assert [row.trade_id for row in other_trades_rows([verified_lifecycle])] == ["life-verified"]

    # Fallback leg contract keys work when legs_json is empty.
    fallback_spread = _make_trade("fb-1", symbol="AAPL", strikes="190/185P", expiration="2026-05-15", legs_json="[]")
    assert journal_leg_contract_keys(fallback_spread) == {
        ("AAPL", date(2026, 5, 15), "put", 190.0),
        ("AAPL", date(2026, 5, 15), "put", 185.0),
    }


def test_calendar_and_monthly_aggregations_parity():
    t_open_mar_close_apr = _make_trade(
        "t1",
        opened_at="2026-03-25T14:00:00+00:00",
        closed_at="2026-04-06T15:00:00+00:00",
        realised_pnl=210.5,
    )
    t_expired_apr = _make_trade(
        "t2",
        opened_at="2026-04-02T14:00:00+00:00",
        closed_at="2026-04-06T20:00:00+00:00",
        realised_pnl=-60.25,
        status="EXPIRED",
    )
    t_unknown_apr = _make_trade(
        "t3",
        opened_at="2026-04-03T14:00:00+00:00",
        closed_at="2026-04-14T15:00:00+00:00",
        realised_pnl=None,
        status="CLOSED",
    )
    t_open = _make_trade(
        "t4",
        opened_at="2026-04-15T14:00:00+00:00",
        closed_at=None,
        realised_pnl=None,
        status="OPEN",
    )
    rows = [t_open_mar_close_apr, t_expired_apr, t_unknown_apr, t_open]

    cal = build_other_trades_calendar(rows, date(2026, 4, 1))
    assert isinstance(cal, ZeroDteCalendar)
    assert cal.symbol == "OTHER"
    assert cal.realised_pnl == 150.25
    assert cal.known_trade_count == 2
    assert cal.unknown_pnl_count == 1
    assert cal.trade_count == 3
    assert cal.days[date(2026, 4, 6)].realised_pnl == 150.25
    assert cal.days[date(2026, 4, 14)].unknown_pnl_count == 1

    monthly_net = other_trades_monthly_net(rows, 2026)
    assert monthly_net == other_trades_close_monthly_net(rows, 2026)
    assert monthly_net[date(2026, 3, 1)] == 0.0
    assert monthly_net[date(2026, 4, 1)] == 150.25

    activity = other_trades_monthly_activity(rows, 2026)
    assert activity[date(2026, 3, 1)] == (1, 0)
    assert activity[date(2026, 4, 1)] == (3, 3)

    assert month_end(date(2024, 2, 1)) == date(2024, 2, 29)
    assert month_end(date(2026, 2, 1)) == date(2026, 2, 28)
    assert shift_dashboard_month(date(2026, 12, 1), 1) == date(2027, 1, 1)
    assert shift_dashboard_month(date(2026, 1, 1), -1) == date(2025, 12, 1)


def test_performance_payload_filters_vix_yoy_insights_and_report():
    vix_map = {
        date(2025, 6, 2): _vix_bar(date(2025, 6, 2), 14.0),
        date(2025, 6, 10): _vix_bar(date(2025, 6, 10), 13.5),
        date(2026, 9, 1): _vix_bar(date(2026, 9, 1), 22.0),
        date(2026, 9, 15): _vix_bar(date(2026, 9, 15), 26.5),
        date(2026, 10, 1): _vix_bar(date(2026, 10, 1), 17.5),
        date(2026, 10, 15): _vix_bar(date(2026, 10, 15), 16.0),
    }

    rows: list[JournalTrade] = []
    # 10 winners in 2025 (SPY put-credit-spread, calm VIX) -> edge call-out
    for idx in range(10):
        rows.append(
            _make_trade(
                f"y25-win-{idx}",
                symbol="SPY",
                strategy_type="put-credit-spread",
                opened_at=f"2025-06-02T14:{idx:02d}:00+00:00",
                closed_at=f"2025-06-10T15:{idx:02d}:00+00:00",
                expiration="2025-07-18",
                dte_at_entry=46,
                realised_pnl=100.0,
                max_risk=400.0,
            )
        )
    # 2 losses in 2025
    for idx in range(2):
        rows.append(
            _make_trade(
                f"y25-loss-{idx}",
                symbol="SPY",
                strategy_type="put-credit-spread",
                opened_at=f"2025-06-02T15:{idx:02d}:00+00:00",
                closed_at=f"2025-06-10T16:{idx:02d}:00+00:00",
                expiration="2025-07-18",
                dte_at_entry=46,
                realised_pnl=-200.0,
                max_risk=400.0,
            )
        )
    # 10 losing QQQ short-dated iron-condors in 2026 (elevated VIX) -> leak call-out + severe losses
    for idx in range(10):
        rows.append(
            _make_trade(
                f"y26-loss-{idx}",
                symbol="QQQ",
                strategy_type="iron-condor",
                opened_at=f"2026-09-01T14:{idx:02d}:00+00:00",
                closed_at=f"2026-09-15T15:{idx:02d}:00+00:00",
                expiration="2026-09-04",
                dte_at_entry=3,
                realised_pnl=-360.0 if idx < 2 else -150.0,
                max_risk=400.0,
            )
        )
    # 2 winners in 2026 (SPY, normal VIX)
    for idx in range(2):
        rows.append(
            _make_trade(
                f"y26-win-{idx}",
                symbol="SPY",
                strategy_type="put-credit-spread",
                opened_at=f"2026-10-01T14:{idx:02d}:00+00:00",
                closed_at=f"2026-10-15T15:{idx:02d}:00+00:00",
                expiration="2026-11-20",
                dte_at_entry=50,
                realised_pnl=120.0,
                max_risk=400.0,
            )
        )
    # Unknown P/L closed trade, unknown-adjustment-P/L closed trade, and open trades
    rows.append(
        _make_trade(
            "unknown-pnl",
            symbol="IWM",
            opened_at="2026-10-01T14:00:00+00:00",
            closed_at="2026-10-15T15:00:00+00:00",
            realised_pnl=None,
            status="CLOSED",
        )
    )
    rows.append(
        _make_trade(
            "adj-unknown-closed",
            symbol="IWM",
            opened_at="2026-10-01T14:05:00+00:00",
            closed_at="2026-10-15T15:05:00+00:00",
            realised_pnl=50.0,
            tags="[ADJUSTMENT-PNL-UNKNOWN]",
            status="CLOSED",
        )
    )
    rows.append(
        _make_trade(
            "open-defined",
            symbol="SPY",
            strategy_type="put-credit-spread",
            closed_at=None,
            realised_pnl=None,
            max_risk=375.0,
            expiration="2026-12-18",
            status="OPEN",
        )
    )
    rows.append(
        _make_trade(
            "open-undefined",
            symbol="AAPL",
            strategy_type="short-put",
            closed_at=None,
            realised_pnl=None,
            max_risk=None,
            expiration="2026-12-19",
            status="OPEN",
        )
    )
    rows.append(
        _make_trade(
            "open-unknown",
            symbol="MSFT",
            strategy_type="put-credit-spread",
            closed_at=None,
            realised_pnl=None,
            max_risk=None,
            expiration="2026-12-20",
            status="OPEN",
        )
    )
    rows.append(
        _make_trade(
            "open-excluded",
            symbol="TSLA",
            closed_at=None,
            realised_pnl=None,
            tags="[POSSIBLE-ADJUSTMENT]",
            expiration="2026-12-21",
            status="OPEN",
        )
    )

    today = date(2026, 11, 1)
    payload = other_trades_performance_payload(rows, today, vix_history=vix_map)
    assert payload["as_of"] == "2026-11-01"
    assert payload["vix_available"] is True
    assert set(payload["periods"]) == {"all", "ytd", "y2025", "last90"}
    assert [yp["key"] for yp in payload["year_periods"]] == ["ytd", "y2025"]

    all_period = payload["periods"]["all"]
    assert all_period["summary"]["n"] == 25
    assert all_period["summary"]["closed"] == 26  # includes unknown-pnl
    assert all_period["adj_unknown"] == 1
    assert all_period["loss_severity"]["severe_n"] == 2
    assert all_period["loss_severity"]["max_n"] == 2
    assert any(item["kind"] == "edge" for item in all_period["insights"])
    assert any(item["kind"] == "leak" for item in all_period["insights"])
    assert any(item["kind"] == "info" for item in all_period["insights"])

    # Open exposure formatting (marker-excluded open row omitted)
    assert [o["symbol"] for o in payload["open"]] == ["SPY", "AAPL", "MSFT"]
    assert [o["risk_text"] for o in payload["open"]] == ["$375", "Undefined", "Unknown"]
    assert other_trade_has_undefined_risk(rows[-3]) is True
    assert other_trade_has_undefined_risk(rows[-4]) is False

    # VIX groups and series populated
    assert all_period["groups"]["vix"]
    assert all_period["groups"]["vix_change"]
    assert all_period["vix_series"]
    assert len(all_period["equity"][0]) == 7

    # YoY bridge exact algebraic decomposition
    bridge = performance_yoy_bridge(payload["periods"]["y2025"]["summary"], payload["periods"]["ytd"]["summary"])
    assert bridge is not None
    reconstructed = round(
        bridge["base_net"] + bridge["volume"] + bridge["win_rate"] + bridge["avg_win"] + bridge["avg_loss"], 2
    )
    assert reconstructed == bridge["curr_net"]
    assert performance_yoy_bridge({"n": 0}, payload["periods"]["ytd"]["summary"]) is None

    # Filtering: symbol case-insensitivity + VIX filter + stable year_periods
    filtered = other_trades_performance_payload(
        rows, today, {"symbol": ["spy"], "vix": ["<15"]}, vix_history=vix_map
    )
    assert filtered["filters"] == {"strategy": [], "symbol": ["SPY"], "dte": [], "vix": ["<15"]}
    assert filtered["periods"]["all"]["summary"]["n"] == 12
    assert [yp["key"] for yp in filtered["year_periods"]] == ["ytd", "y2025"]

    with pytest.raises(ValueError, match="Unknown DTE filter"):
        normalize_performance_filters({"dte": ["bad-dte"]})
    with pytest.raises(ValueError, match="Unknown VIX filter"):
        normalize_performance_filters({"vix": ["bad-vix"]})

    # Standalone HTML & Markdown report builder
    snapshot = AccountBalanceSnapshot(
        source_account="ACCT1",
        snapshot_date="2026-11-01",
        net_liquidating_value=50000.0,
        captured_at="2026-11-01T12:00:00+00:00",
    )
    report = build_other_trades_performance_report(
        payload,
        snapshot=snapshot,
        period_key="nonexistent-falls-back-to-all",
        from_year="2025",
        to_year="2026",
        generated_at="2026-11-01 12:00 UTC",
    )
    assert report["period"] == "all"
    assert report["filename_html"] == "other-trades-performance-report-2026-11-01.html"
    assert report["filename_md"] == "other-trades-performance-report-2026-11-01.md"
    assert "P&L Bridge Decomposition" in report["markdown"]
    assert "Verified NLV $50,000.00" in report["html"]
    assert "By Entry VIX Regime" in report["html"]


def test_compact_strategy_payload_pools_only_when_multiple_small_strategies():
    base_rows = [
        _make_trade(f"pcs-{i}", strategy_type="put-credit-spread", realised_pnl=100.0)
        for i in range(6)
    ]
    one_small = base_rows + [_make_trade("small-1", strategy_type="long-call", realised_pnl=50.0)]
    two_small = one_small + [_make_trade("small-2", strategy_type="long-put", realised_pnl=-40.0)]

    assert [r["key"] for r in compact_strategy_payload(one_small)] == ["put-credit-spread", "long-call"]
    assert [r["key"] for r in compact_strategy_payload(two_small)] == ["put-credit-spread", "OTHER"]
