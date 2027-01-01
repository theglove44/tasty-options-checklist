import asyncio
import csv
import errno
import json
import math
import time
from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
from types import SimpleNamespace

import pytest

from journal import db as journal_db
from journal.models import JournalTrade
from journal.stats import group_stats, premium_capture, return_on_debit, stat_block
from tasty.dashboard_transactions import (
    dashboard_trade_details_from_api_records,
    dashboard_trade_details_from_csv,
    load_dashboard_trade_detail_cache,
    write_dashboard_trade_detail_cache,
)
from tasty.watchlists import resolve_symbols
import tasty_checklist as checklist_module

from tasty_checklist import (
    ChainOption,
    ClosingFill,
    OptionLeg,
    PortfolioState,
    QuotePoint,
    Settings,
    StrategyCandidate,
    StrategyType,
    AUTO_WIDTH_BLOCK_REASON,
    _ivr_from_metric,
    annotate_candidate_market_data,
    best_actionable_setup,
    best_existing_position_blocked_setup,
    build_zero_dte_calendar,
    bucket_open_strategies,
    calculate_defined_risk_max_loss,
    build_candidates,
    candidate_breakevens,
    candidate_entry_guidance,
    candidate_explanation_lines,
    candidate_legs_line,
    candidate_management_guidance,
    candidate_side_lines,
    check_risk,
    classify_portfolio_health,
    compact_tags,
    collect_greek_points,
    collect_quotes,
    collect_scan_market_data,
    DXLinkScanMarketData,
    dte_bucket_label,
    entry_quality,
    EntryQuality,
    evaluate_symbol_scan,
    fill_efficiency,
    fill_quality,
    GreekPoint,
    group_open_strategies,
    journal_live_pnl_for_strategy,
    journal_live_pnl_text,
    journal_entry_text,
    journal_exit_text,
    journal_trade_from_strategy,
    leg_live_pnl,
    leg_liquidity_grade,
    leg_spread_pct,
    liquidity_quality,
    limited_symbols,
    live_close_debit,
    main_no_trade_reason,
    MarketDataStatus,
    MarketDataSnapshotCache,
    MarketContext,
    minimum_account_size_for,
    monitor_row,
    monitor_result_rank,
    monitor_machine_response,
    PositionLeg,
    PortfolioBucket,
    pnl_text,
    print_data_quality,
    print_candidate_panels,
    print_watchlist_results,
    prefilter_symbols_by_ivr,
    print_monitor_plain,
    portfolio_scan_notes,
    quality_if_portfolio_risk_allowed,
    reasonable_greek_options,
    reconcile_trade_close_from_fills,
    RiskDecision,
    scan_machine_response,
    build_parser,
    parse_widths,
    select_auto_width_candidates,
    select_target_expiration,
    scan_watchlist,
    scored_entry_quality,
    smallest_available_candidate,
    sort_symbol_results,
    index_0dte_history_trades_from_records,
    strategy_live_pnl,
    SymbolScanResult,
    sync_journal,
    validate_candidate_structure,
    verdict_line,
    watchlist_status,
    write_zero_dte_dashboard,
    zero_dte_week_total,
)


def test_iron_condor_risk_uses_one_side_width_minus_credit():
    candidate = StrategyCandidate(
        strategy=StrategyType.IRON_CONDOR,
        underlying="SPY",
        expiration=date(2026, 6, 19),
        dte=43,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY P1", streamer_symbol=".P1", option_type="put", strike=500, expiration=date(2026, 6, 19), quantity=-1, delta=-0.2, quote=QuotePoint(symbol=".P1", bid=1.2, ask=1.3)),
            OptionLeg(role="long_put", occ_symbol="SPY P2", streamer_symbol=".P2", option_type="put", strike=495, expiration=date(2026, 6, 19), quantity=1, delta=-0.1, quote=QuotePoint(symbol=".P2", bid=0.4, ask=0.5)),
            OptionLeg(role="short_call", occ_symbol="SPY C1", streamer_symbol=".C1", option_type="call", strike=560, expiration=date(2026, 6, 19), quantity=-1, delta=0.2, quote=QuotePoint(symbol=".C1", bid=1.1, ask=1.2)),
            OptionLeg(role="long_call", occ_symbol="SPY C2", streamer_symbol=".C2", option_type="call", strike=565, expiration=date(2026, 6, 19), quantity=1, delta=0.1, quote=QuotePoint(symbol=".C2", bid=0.3, ask=0.4)),
        ],
    )

    assert candidate.credit_mid == 1.6
    assert candidate.max_width == 5
    assert candidate.max_risk == 340
    assert candidate.delta_exposure == 0


def test_guardrail_blocks_position_count_and_trade_risk():
    candidate = StrategyCandidate(
        strategy=StrategyType.PUT_CREDIT_SPREAD,
        underlying="SPY",
        expiration=date(2026, 6, 19),
        dte=43,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY P1", streamer_symbol=".P1", option_type="put", strike=500, expiration=date(2026, 6, 19), quantity=-1, delta=-0.2, quote=QuotePoint(symbol=".P1", bid=1.0, ask=1.1)),
            OptionLeg(role="long_put", occ_symbol="SPY P2", streamer_symbol=".P2", option_type="put", strike=490, expiration=date(2026, 6, 19), quantity=1, delta=-0.1, quote=QuotePoint(symbol=".P2", bid=0.2, ask=0.3)),
        ],
    )
    settings = Settings(max_trade_risk_pct=0.01, max_open_positions=1)
    state = PortfolioState(net_liq=25_000, open_positions=1, open_risk=0)

    decision = check_risk(candidate, state, settings)

    assert not decision.allowed
    assert any("trade risk" in reason for reason in decision.reasons)
    assert any("position count" in reason for reason in decision.reasons)


def test_put_credit_spread_never_selects_call_long_leg():
    exp = date(2026, 5, 29)
    options = [
        ChainOption("SPY  260529P00710000", ".SPY260529P710", "put", 710, exp),
        ChainOption("SPY  260529C00705000", ".SPY260529C705", "call", 705, exp),
        ChainOption("SPY  260529P00705000", ".SPY260529P705", "put", 705, exp),
    ]
    greeks = {
        ".SPY260529P710": -0.20,
        ".SPY260529C705": 0.50,
        ".SPY260529P705": -0.10,
    }

    candidates = build_candidates("SPY", exp, 22, options, greeks, {}, 5, 0.20, require_quotes=False)
    put_spread = next(c for c in candidates if c.strategy == StrategyType.PUT_CREDIT_SPREAD)

    long_leg = next(leg for leg in put_spread.legs if leg.role == "long_put")
    assert long_leg.option_type == "put"
    assert long_leg.occ_symbol == "SPY  260529P00705000"
    assert long_leg.strike == 705


def test_call_credit_spread_never_selects_put_long_leg():
    exp = date(2026, 5, 29)
    options = [
        ChainOption("SPY  260529C00710000", ".SPY260529C710", "call", 710, exp),
        ChainOption("SPY  260529P00715000", ".SPY260529P715", "put", 715, exp),
        ChainOption("SPY  260529C00715000", ".SPY260529C715", "call", 715, exp),
    ]
    greeks = {
        ".SPY260529C710": 0.20,
        ".SPY260529P715": -0.50,
        ".SPY260529C715": 0.10,
    }

    candidates = build_candidates("SPY", exp, 22, options, greeks, {}, 5, 0.20, require_quotes=False)
    call_spread = next(c for c in candidates if c.strategy == StrategyType.CALL_CREDIT_SPREAD)

    long_leg = next(leg for leg in call_spread.legs if leg.role == "long_call")
    assert long_leg.option_type == "call"
    assert long_leg.occ_symbol == "SPY  260529C00715000"
    assert long_leg.strike == 715


def _chain_for_all_credit_strategies():
    exp = date(2026, 5, 29)
    options = [
        ChainOption("SPY  260529P00705000", ".SPY260529P705", "put", 705, exp),
        ChainOption("SPY  260529P00710000", ".SPY260529P710", "put", 710, exp),
        ChainOption("SPY  260529C00760000", ".SPY260529C760", "call", 760, exp),
        ChainOption("SPY  260529C00765000", ".SPY260529C765", "call", 765, exp),
    ]
    greeks = {
        ".SPY260529P705": -0.10,
        ".SPY260529P710": -0.20,
        ".SPY260529C760": 0.20,
        ".SPY260529C765": 0.10,
    }
    return exp, options, greeks


def _built_strategy_values_for_context(context: MarketContext, ignore_thesis_filter: bool = False):
    exp, options, greeks = _chain_for_all_credit_strategies()
    allowed = checklist_module.allowed_strategies_for_context(context, ignore_thesis_filter=ignore_thesis_filter)
    candidates = build_candidates(
        "SPY",
        exp,
        22,
        options,
        greeks,
        {},
        5,
        0.20,
        require_quotes=False,
        allowed_strategies=allowed,
    )
    return {candidate.strategy for candidate in candidates}


def test_bullish_trend_does_not_build_call_spread_by_default():
    context = MarketContext(symbol="SPY", current_price=735, trend_state="BULLISH", support=700, resistance=760)

    strategies = _built_strategy_values_for_context(context)

    assert StrategyType.PUT_CREDIT_SPREAD in strategies
    assert StrategyType.CALL_CREDIT_SPREAD not in strategies


def test_bearish_trend_does_not_build_put_spread_by_default():
    context = MarketContext(symbol="SPY", current_price=735, trend_state="BEARISH", support=700, resistance=760)

    strategies = _built_strategy_values_for_context(context)

    assert StrategyType.CALL_CREDIT_SPREAD in strategies
    assert StrategyType.PUT_CREDIT_SPREAD not in strategies


def test_neutral_trend_build_filter_allows_iron_condor():
    context = MarketContext(symbol="SPY", current_price=735, trend_state="NEUTRAL", support=700, resistance=760)

    strategies = _built_strategy_values_for_context(context)

    assert StrategyType.IRON_CONDOR in strategies


def test_extended_up_excludes_call_spread_and_iron_condor_by_default():
    context = MarketContext(symbol="SPY", current_price=760, trend_state="EXTENDED_UP", support=700, resistance=760)

    strategies = _built_strategy_values_for_context(context)

    assert strategies == {StrategyType.PUT_CREDIT_SPREAD}


def test_ignore_thesis_filter_builds_incompatible_strategy_but_tags_it():
    context = MarketContext(symbol="SPY", current_price=735, trend_state="BULLISH", support=700, resistance=760)
    exp, options, greeks = _chain_for_all_credit_strategies()
    allowed = checklist_module.allowed_strategies_for_context(context, ignore_thesis_filter=True)

    candidates = build_candidates("SPY", exp, 22, options, greeks, {}, 5, 0.20, require_quotes=False, allowed_strategies=allowed)
    call = next(candidate for candidate in candidates if candidate.strategy == StrategyType.CALL_CREDIT_SPREAD)

    assert "[THESIS-MISMATCH]" in checklist_module.market_context_tags(call, context)


def test_explicit_call_spread_under_bullish_trend_is_built_and_marked_mismatch():
    context = MarketContext(symbol="SPY", current_price=735, trend_state="BULLISH", support=700, resistance=760)
    exp, options, greeks = _chain_for_all_credit_strategies()
    allowed = checklist_module.allowed_strategies_for_context(context, StrategyType.CALL_CREDIT_SPREAD)

    candidates = build_candidates("SPY", exp, 22, options, greeks, {}, 5, 0.20, require_quotes=False, allowed_strategies=allowed)
    result = _market_result(candidates[0], context)

    assert candidates[0].strategy == StrategyType.CALL_CREDIT_SPREAD
    assert result.status == "SETUP-BLOCK"
    assert "[THESIS-MISMATCH]" in result.note
    assert checklist_module.requested_strategy_conflict_reason(StrategyType.CALL_CREDIT_SPREAD, context) == "Requested strategy conflicts with bullish thesis."


def test_best_rejected_candidate_has_no_thesis_excluded_default_candidate():
    context = MarketContext(symbol="SPY", current_price=735, trend_state="BULLISH", support=700, resistance=760)
    exp, options, greeks = _chain_for_all_credit_strategies()
    allowed = checklist_module.allowed_strategies_for_context(context)

    candidates = build_candidates("SPY", exp, 22, options, greeks, {}, 5, 0.20, require_quotes=False, allowed_strategies=allowed)
    results = [_market_result(candidate, context) for candidate in candidates]

    assert all(result.strategy != "call-credit-spread" for result in results)
    assert checklist_module.best_rejected_candidate_setup(results) is None


def test_iron_condor_display_includes_all_four_legs():
    exp = date(2026, 5, 29)
    candidate = StrategyCandidate(
        strategy=StrategyType.IRON_CONDOR,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY P696", streamer_symbol=".P696", option_type="put", strike=696, expiration=exp, quantity=-1),
            OptionLeg(role="long_put", occ_symbol="SPY P694", streamer_symbol=".P694", option_type="put", strike=694, expiration=exp, quantity=1),
            OptionLeg(role="short_call", occ_symbol="SPY C762", streamer_symbol=".C762", option_type="call", strike=762, expiration=exp, quantity=-1),
            OptionLeg(role="long_call", occ_symbol="SPY C764", streamer_symbol=".C764", option_type="call", strike=764, expiration=exp, quantity=1),
        ],
    )

    assert candidate_legs_line(candidate) == "legs: sell 696P / buy 694P / sell 762C / buy 764C"


def test_put_and_call_spread_display_includes_both_legs():
    exp = date(2026, 5, 29)
    put_spread = StrategyCandidate(
        strategy=StrategyType.PUT_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY P696", streamer_symbol=".P696", option_type="put", strike=696, expiration=exp, quantity=-1),
            OptionLeg(role="long_put", occ_symbol="SPY P694", streamer_symbol=".P694", option_type="put", strike=694, expiration=exp, quantity=1),
        ],
    )
    call_spread = StrategyCandidate(
        strategy=StrategyType.CALL_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_call", occ_symbol="SPY C762", streamer_symbol=".C762", option_type="call", strike=762, expiration=exp, quantity=-1),
            OptionLeg(role="long_call", occ_symbol="SPY C764", streamer_symbol=".C764", option_type="call", strike=764, expiration=exp, quantity=1),
        ],
    )

    assert candidate_legs_line(put_spread) == "legs: sell 696P / buy 694P"
    assert candidate_legs_line(call_spread) == "legs: sell 762C / buy 764C"


def test_malformed_mixed_type_spread_is_rejected():
    exp = date(2026, 5, 29)
    candidate = StrategyCandidate(
        strategy=StrategyType.PUT_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY  260529P00710000", streamer_symbol=".P710", option_type="put", strike=710, expiration=exp, quantity=-1),
            OptionLeg(role="long_put", occ_symbol="SPY  260529C00705000", streamer_symbol=".C705", option_type="put", strike=705, expiration=exp, quantity=1),
        ],
    )

    is_valid, reason = validate_candidate_structure(candidate, requested_width=5)

    assert not is_valid
    assert "OCC symbol is call" in reason


def test_scan_default_width_uses_auto():
    args = build_parser().parse_args(["scan", "SPY"])

    assert args.width == "auto"
    assert parse_widths(args.width) == (True, [1.0, 2.0, 3.0, 5.0])


def test_explicit_fixed_width_preserves_fixed_width_behavior():
    args = build_parser().parse_args(["scan", "SPY", "--width", "5"])

    assert args.width == "5"
    assert parse_widths(args.width) == (False, [5.0])


def test_auto_width_returns_widest_candidate_that_fits_trade_risk():
    exp = date(2026, 5, 29)
    state = PortfolioState(net_liq=3_681, open_positions=0, open_risk=0)
    settings = Settings(max_trade_risk_pct=0.02)
    one_wide = StrategyCandidate(
        strategy=StrategyType.PUT_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY  260529P00710000", streamer_symbol=".P710", option_type="put", strike=710, expiration=exp, quantity=-1, delta=-0.2, quote=QuotePoint(symbol=".P710", bid=0.55, ask=0.60)),
            OptionLeg(role="long_put", occ_symbol="SPY  260529P00709000", streamer_symbol=".P709", option_type="put", strike=709, expiration=exp, quantity=1, delta=-0.1, quote=QuotePoint(symbol=".P709", bid=0.20, ask=0.25)),
        ],
    )
    two_wide = StrategyCandidate(
        strategy=StrategyType.PUT_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY  260529P00710000", streamer_symbol=".P710", option_type="put", strike=710, expiration=exp, quantity=-1, delta=-0.2, quote=QuotePoint(symbol=".P710", bid=0.80, ask=0.85)),
            OptionLeg(role="long_put", occ_symbol="SPY  260529P00708000", streamer_symbol=".P708", option_type="put", strike=708, expiration=exp, quantity=1, delta=-0.1, quote=QuotePoint(symbol=".P708", bid=0.30, ask=0.35)),
        ],
    )

    selected = select_auto_width_candidates([one_wide, two_wide], state, settings)

    assert len(selected) == 1
    assert selected[0].max_width == 1
    assert selected[0].max_risk <= state.net_liq * settings.max_trade_risk_pct


def test_auto_width_chooses_smaller_valid_spread_when_five_wide_exceeds_risk():
    exp = date(2026, 5, 29)
    state = PortfolioState(net_liq=10_000, open_positions=0, open_risk=0)
    settings = Settings(max_trade_risk_pct=0.02)
    one_wide = StrategyCandidate(
        strategy=StrategyType.PUT_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY  260529P00710000", streamer_symbol=".P710", option_type="put", strike=710, expiration=exp, quantity=-1, delta=-0.2, quote=QuotePoint(symbol=".P710", bid=0.35, ask=0.40)),
            OptionLeg(role="long_put", occ_symbol="SPY  260529P00709000", streamer_symbol=".P709", option_type="put", strike=709, expiration=exp, quantity=1, delta=-0.1, quote=QuotePoint(symbol=".P709", bid=0.10, ask=0.15)),
        ],
    )
    two_wide = StrategyCandidate(
        strategy=StrategyType.PUT_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY  260529P00710000", streamer_symbol=".P710", option_type="put", strike=710, expiration=exp, quantity=-1, delta=-0.2, quote=QuotePoint(symbol=".P710", bid=0.65, ask=0.70)),
            OptionLeg(role="long_put", occ_symbol="SPY  260529P00708000", streamer_symbol=".P708", option_type="put", strike=708, expiration=exp, quantity=1, delta=-0.1, quote=QuotePoint(symbol=".P708", bid=0.20, ask=0.25)),
        ],
    )
    five_wide = StrategyCandidate(
        strategy=StrategyType.PUT_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY  260529P00710000", streamer_symbol=".P710", option_type="put", strike=710, expiration=exp, quantity=-1, delta=-0.2, quote=QuotePoint(symbol=".P710", bid=1.10, ask=1.20)),
            OptionLeg(role="long_put", occ_symbol="SPY  260529P00705000", streamer_symbol=".P705", option_type="put", strike=705, expiration=exp, quantity=1, delta=-0.1, quote=QuotePoint(symbol=".P705", bid=0.20, ask=0.30)),
        ],
    )

    selected = select_auto_width_candidates([one_wide, five_wide, two_wide], state, settings)

    assert len(selected) == 1
    assert selected[0].max_width == 2
    assert selected[0].max_risk <= state.net_liq * settings.max_trade_risk_pct


def test_auto_width_returns_empty_when_no_candidate_fits_trade_risk():
    exp = date(2026, 5, 29)
    state = PortfolioState(net_liq=3_681, open_positions=0, open_risk=0)
    settings = Settings(max_trade_risk_pct=0.02)
    candidate = StrategyCandidate(
        strategy=StrategyType.CALL_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_call", occ_symbol="SPY  260529C00710000", streamer_symbol=".C710", option_type="call", strike=710, expiration=exp, quantity=-1, delta=0.2, quote=QuotePoint(symbol=".C710", bid=0.20, ask=0.25)),
            OptionLeg(role="long_call", occ_symbol="SPY  260529C00711000", streamer_symbol=".C711", option_type="call", strike=711, expiration=exp, quantity=1, delta=0.1, quote=QuotePoint(symbol=".C711", bid=0.05, ask=0.10)),
        ],
    )

    selected = select_auto_width_candidates([candidate], state, settings)

    assert selected == []
    assert AUTO_WIDTH_BLOCK_REASON == "NO TRADE: smallest available spread still exceeds risk limit."


def test_smallest_available_spread_and_min_account_size_for_no_fit_message():
    exp = date(2026, 5, 29)
    settings = Settings(max_trade_risk_pct=0.02)
    one_wide = StrategyCandidate(
        strategy=StrategyType.CALL_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_call", occ_symbol="SPY  260529C00710000", streamer_symbol=".C710", option_type="call", strike=710, expiration=exp, quantity=-1, delta=0.2, quote=QuotePoint(symbol=".C710", bid=0.20, ask=0.25)),
            OptionLeg(role="long_call", occ_symbol="SPY  260529C00711000", streamer_symbol=".C711", option_type="call", strike=711, expiration=exp, quantity=1, delta=0.1, quote=QuotePoint(symbol=".C711", bid=0.05, ask=0.10)),
        ],
    )
    two_wide = StrategyCandidate(
        strategy=StrategyType.CALL_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_call", occ_symbol="SPY  260529C00710000", streamer_symbol=".C710", option_type="call", strike=710, expiration=exp, quantity=-1, delta=0.2, quote=QuotePoint(symbol=".C710", bid=0.45, ask=0.50)),
            OptionLeg(role="long_call", occ_symbol="SPY  260529C00712000", streamer_symbol=".C712", option_type="call", strike=712, expiration=exp, quantity=1, delta=0.1, quote=QuotePoint(symbol=".C712", bid=0.10, ask=0.15)),
        ],
    )

    smallest = smallest_available_candidate([two_wide, one_wide])

    assert smallest == one_wide
    assert smallest.max_risk == 85
    assert minimum_account_size_for(smallest, settings) == 4250


def _put_spread_with_credit(short_bid: float, short_ask: float, long_bid: float, long_ask: float) -> StrategyCandidate:
    exp = date(2026, 5, 29)
    return StrategyCandidate(
        strategy=StrategyType.PUT_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY  260529P00710000", streamer_symbol=".P710", option_type="put", strike=710, expiration=exp, quantity=-1, delta=-0.2, quote=QuotePoint(symbol=".P710", bid=short_bid, ask=short_ask)),
            OptionLeg(role="long_put", occ_symbol="SPY  260529P00705000", streamer_symbol=".P705", option_type="put", strike=705, expiration=exp, quantity=1, delta=-0.1, quote=QuotePoint(symbol=".P705", bid=long_bid, ask=long_ask)),
        ],
    )


def _call_spread_with_credit(short_bid: float, short_ask: float, long_bid: float, long_ask: float) -> StrategyCandidate:
    exp = date(2026, 5, 29)
    return StrategyCandidate(
        strategy=StrategyType.CALL_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_call", occ_symbol="SPY  260529C00760000", streamer_symbol=".C760", option_type="call", strike=760, expiration=exp, quantity=-1, delta=0.2, quote=QuotePoint(symbol=".C760", bid=short_bid, ask=short_ask)),
            OptionLeg(role="long_call", occ_symbol="SPY  260529C00765000", streamer_symbol=".C765", option_type="call", strike=765, expiration=exp, quantity=1, delta=0.1, quote=QuotePoint(symbol=".C765", bid=long_bid, ask=long_ask)),
        ],
    )


def _iron_condor_with_credit() -> StrategyCandidate:
    exp = date(2026, 5, 29)
    return StrategyCandidate(
        strategy=StrategyType.IRON_CONDOR,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY P710", streamer_symbol=".P710", option_type="put", strike=710, expiration=exp, quantity=-1, delta=-0.2, quote=QuotePoint(symbol=".P710", bid=0.8, ask=0.82)),
            OptionLeg(role="long_put", occ_symbol="SPY P705", streamer_symbol=".P705", option_type="put", strike=705, expiration=exp, quantity=1, delta=-0.1, quote=QuotePoint(symbol=".P705", bid=0.2, ask=0.21)),
            OptionLeg(role="short_call", occ_symbol="SPY C760", streamer_symbol=".C760", option_type="call", strike=760, expiration=exp, quantity=-1, delta=0.2, quote=QuotePoint(symbol=".C760", bid=0.8, ask=0.82)),
            OptionLeg(role="long_call", occ_symbol="SPY C765", streamer_symbol=".C765", option_type="call", strike=765, expiration=exp, quantity=1, delta=0.1, quote=QuotePoint(symbol=".C765", bid=0.2, ask=0.21)),
        ],
    )


def _result_for_candidate(candidate: StrategyCandidate, state: PortfolioState, settings: Settings) -> SymbolScanResult:
    decision = check_risk(candidate, state, settings)
    quality = entry_quality(candidate, decision)
    return SymbolScanResult(
        symbol=candidate.underlying,
        status=watchlist_status(candidate, quality, decision),
        strategy=candidate.strategy.value,
        credit_to_width=candidate.credit_to_width,
        max_risk=candidate.max_risk,
        fill_quality=quality.fill_quality,
        note=" ".join(compact_tags(candidate, quality, decision)),
        candidate=candidate,
        quality=quality,
        decision=decision,
    )


def test_market_context_prefers_put_spread_in_bullish_trend():
    state = PortfolioState(net_liq=50_000, open_positions=0, open_risk=0)
    settings = Settings()
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=700, high20=750, low20=700, support=700, resistance=750, trend_state="BULLISH", catalyst_status="NONE")
    put = _put_spread_with_credit(0.8, 0.85, 0.2, 0.25)
    call = _call_spread_with_credit(0.8, 0.85, 0.2, 0.25)

    best = checklist_module.best_candidate_for_symbol([call, put], state, settings, market_context=context)

    assert best is not None
    assert best[0].strategy == StrategyType.PUT_CREDIT_SPREAD


def test_bullish_trend_blocks_call_spread_from_best_actionable_setup():
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=700, high20=750, low20=720, support=720, resistance=750, trend_state="BULLISH", catalyst_status="NONE")
    call = _market_result(_call_spread_with_credit(1.00, 1.01, 0.20, 0.21), context)
    put = _market_result(_put_spread_with_credit(1.00, 1.01, 0.20, 0.21), context)

    assert call.status == "SETUP-BLOCK"
    assert "[THESIS-MISMATCH]" in call.note
    assert best_actionable_setup([call, put]) == put


def test_bearish_trend_blocks_put_spread_from_best_actionable_setup():
    context = MarketContext(symbol="SPY", current_price=735, ma20=745, ma50=760, high20=750, low20=720, support=720, resistance=750, trend_state="BEARISH", catalyst_status="NONE")
    put = _market_result(_put_spread_with_credit(1.00, 1.01, 0.20, 0.21), context)
    call = _market_result(_call_spread_with_credit(1.00, 1.01, 0.20, 0.21), context)

    assert put.status == "SETUP-BLOCK"
    assert "[THESIS-MISMATCH]" in put.note
    assert best_actionable_setup([put, call]) == call


def test_neutral_trend_allows_iron_condor():
    candidate = _iron_condor_with_credit()
    context = MarketContext(symbol="SPY", current_price=735, ma20=735, ma50=735, high20=750, low20=720, support=720, resistance=750, trend_state="NEUTRAL", catalyst_status="NONE")

    result = _market_result(candidate, context)

    assert result.status == "PASS"
    assert "[THESIS-MISMATCH]" not in result.note


def test_thesis_mismatch_candidate_is_tagged_and_explained(capsys):
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=700, high20=750, low20=720, support=720, resistance=750, trend_state="BULLISH", catalyst_status="NONE")
    result = _market_result(_call_spread_with_credit(1.00, 1.01, 0.20, 0.21), context)

    print_watchlist_results("Manual symbols", PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings(), [result], hide_blocked=False, verbose_explain=True)
    output = capsys.readouterr().out

    assert result.status == "SETUP-BLOCK"
    assert "[THESIS-MISMATCH]" in result.note
    assert "SETUP-BLOCK" in output
    assert "[THESIS-MISMATCH]" in output
    assert "Preferred structure: put-credit-spread" in output
    assert "Rejected: call-credit-spread conflicts with bullish thesis" in output
    explanation = "\n".join(candidate_explanation_lines(result.candidate, result.quality, result.decision, context, 45, "monthly", verbose=True))
    assert "SPY call-credit-spread blocked because trend is BULLISH and call credit spreads are bearish." in explanation


def test_best_setup_selection_skips_thesis_mismatch_candidates():
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=700, high20=750, low20=720, support=720, resistance=750, trend_state="BULLISH", catalyst_status="NONE")
    mismatch = _market_result(_call_spread_with_credit(1.50, 1.51, 0.20, 0.21), context)
    allowed = _market_result(_put_spread_with_credit(1.00, 1.01, 0.20, 0.21), context)

    assert checklist_module.best_candidate_setup([mismatch, allowed]) == allowed


def test_extended_trend_marks_iron_condor_confirm_not_pass():
    candidate = _iron_condor_with_credit()
    decision = RiskDecision(allowed=True)
    context = MarketContext(symbol="SPY", current_price=760, ma20=730, ma50=700, high20=760, low20=700, support=700, resistance=760, atr=10, trend_state="EXTENDED_UP", catalyst_status="NONE")

    quality = scored_entry_quality(candidate, decision, market_context=context)

    assert quality.status == "PASS-BUT-CONFIRM"
    assert "[TREND-RISK]" in quality.liquidity_tags
    assert "VALID BUT CONFIRM" in verdict_line(candidate, quality)


def test_range_risk_tag_when_short_put_is_near_support():
    candidate = _put_spread_with_credit(0.8, 0.85, 0.2, 0.25)
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=700, high20=750, low20=711, support=711, resistance=750, atr=4, trend_state="BULLISH", catalyst_status="NONE")

    quality = scored_entry_quality(candidate, RiskDecision(allowed=True), market_context=context)

    assert "[RANGE-RISK]" in quality.liquidity_tags
    assert "short strike near recent range" in quality.warnings


def test_earnings_inside_trade_window_blocks_equity_setup():
    candidate = _put_spread_with_credit(0.8, 0.85, 0.2, 0.25)
    context = MarketContext(symbol="AAPL", current_price=735, ma20=725, ma50=700, high20=750, low20=700, support=700, resistance=750, trend_state="BULLISH", earnings_date=date(2026, 5, 20), catalyst_status="EARNINGS_SOON")

    quality = scored_entry_quality(candidate, RiskDecision(allowed=True), market_context=context)

    assert quality.status == "BLOCK"
    assert "[EARNINGS-RISK]" in quality.liquidity_tags


def test_expanded_explanation_lists_strategy_expiry_filters_and_missing_filters():
    candidate = _iron_condor_with_credit()
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=724, high20=760, low20=700, support=700, resistance=760, trend_state="NEUTRAL", catalyst_status="NONE")
    quality = scored_entry_quality(candidate, RiskDecision(allowed=True), market_context=context)

    lines = candidate_explanation_lines(candidate, quality, RiskDecision(allowed=True), context, 45, "monthly", verbose=True)
    text = "\n".join(lines)

    assert "Strategy reason:" in text
    assert "Strike reason:" in text
    assert "Expiry reason:" in text
    assert "Monthly expiry closest to target 45 DTE." in text
    assert "Filters passed:" in text
    assert "Not applied:" in text


def _market_result(candidate: StrategyCandidate, context: MarketContext, state: PortfolioState | None = None) -> SymbolScanResult:
    state = state or PortfolioState(net_liq=50_000, open_positions=0, open_risk=0)
    decision = check_risk(candidate, state, Settings())
    quality = scored_entry_quality(candidate, decision, market_context=context)
    return SymbolScanResult(
        symbol=candidate.underlying,
        status=watchlist_status(candidate, quality, decision),
        strategy=candidate.strategy.value,
        credit_to_width=candidate.credit_to_width,
        max_risk=candidate.max_risk,
        fill_quality=quality.fill_quality,
        note=" ".join(compact_tags(candidate, quality, decision)),
        candidate=candidate,
        quality=quality,
        decision=decision,
        target_dte=45,
        expiration_cycle="monthly",
        market_context=context,
    )


def test_range_risk_setup_is_not_labelled_best_actionable(capsys):
    candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=700, high20=760, low20=700, support=700, resistance=760, trend_state="BULLISH", catalyst_status="NONE")
    result = _market_result(candidate, context)

    print_watchlist_results("Manual symbols", PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings(), [result], hide_blocked=False)
    output = capsys.readouterr().out

    assert result.status == "PASS-BUT-CONFIRM"
    assert "[RANGE-RISK]" in result.note
    assert "Best Candidate" in output
    assert "Best Actionable Setup" not in output


def test_wait_optional_setup_is_not_labelled_best_actionable(capsys):
    candidate = _put_spread_with_credit(0.80, 0.85, 0.30, 0.35)
    result = _result_for_candidate(candidate, PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings())

    print_watchlist_results("Manual symbols", PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings(), [result], hide_blocked=False)
    output = capsys.readouterr().out

    assert result.status == "PASS-BUT-SKINNY"
    assert "Best Candidate" in output
    assert "Best Actionable Setup" not in output


def test_clean_pass_setup_can_be_labelled_best_actionable(capsys):
    candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=700, high20=760, low20=720, support=720, resistance=760, trend_state="BULLISH", catalyst_status="NONE")
    result = _market_result(candidate, context)

    print_watchlist_results(
        "Manual symbols",
        PortfolioState(net_liq=50_000, open_positions=0, open_risk=0),
        Settings(),
        [result],
        hide_blocked=False,
        total_symbols_scanned=1,
        scan_timestamp=datetime(2026, 5, 26, 14, 30, tzinfo=timezone.utc),
    )
    output = capsys.readouterr().out

    assert result.status == "PASS"
    assert "Best Actionable Setup" in output
    assert "Watchlist: Manual symbols" in output
    assert "Total symbols scanned: 1" in output
    assert "Timestamp: 2026-05-26T14:30:00+00:00" in output
    assert "Skipped due to IVR: 0" in output
    assert "Skipped due to thesis: 0" in output
    assert "Skipped due to liquidity: 0" in output
    assert "Best setup status: actionable" in output
    assert "Actionable because: risk fits, live data, fill clean, thesis compatible" in output


def test_put_spread_short_strike_inside_range_adds_range_risk():
    candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=700, high20=760, low20=700, support=700, resistance=760, trend_state="BULLISH", catalyst_status="NONE")
    result = _market_result(candidate, context)

    assert "[RANGE-RISK]" in result.note
    assert result.status == "PASS-BUT-CONFIRM"


def test_iron_condor_with_either_short_strike_inside_range_adds_range_risk():
    candidate = _iron_condor_with_credit()
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=724, high20=750, low20=700, support=700, resistance=750, trend_state="NEUTRAL", catalyst_status="NONE")
    result = _market_result(candidate, context)

    assert "[RANGE-RISK]" in result.note
    assert result.status == "PASS-BUT-CONFIRM"


def test_footer_says_no_clean_actionable_when_only_downgraded_candidates(capsys):
    candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    context = MarketContext(symbol="SPY", current_price=735, ma20=725, ma50=700, high20=760, low20=700, support=700, resistance=760, trend_state="BULLISH", catalyst_status="NONE")
    result = _market_result(candidate, context)

    print_watchlist_results("Manual symbols", PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings(), [result], hide_blocked=False)
    output = capsys.readouterr().out

    assert "No clean actionable setup passed." in output
    assert "Best non-actionable candidate: SPY put-credit-spread" in output
    assert "Reason: range-risk" in output
    assert "Best setup status: non-actionable" in output
    assert "Non-actionable because: range-risk" in output
    assert "Main reason no trade passed: trade passed" not in output
    assert "Best setup if portfolio risk allowed" not in output


def test_footer_only_mentions_portfolio_risk_for_portfolio_block(capsys):
    candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    result = _result_for_candidate(
        candidate,
        PortfolioState(net_liq=5_000, open_positions=0, open_risk=900),
        Settings(max_trade_risk_pct=0.10, max_portfolio_risk_pct=0.20),
    )

    print_watchlist_results(
        "Manual symbols",
        PortfolioState(net_liq=5_000, open_positions=0, open_risk=900),
        Settings(max_trade_risk_pct=0.10, max_portfolio_risk_pct=0.20),
        [result],
        hide_blocked=False,
    )
    output = capsys.readouterr().out

    assert result.status == "PORTFOLIO-BLOCK"
    assert "Best setup if portfolio risk allowed: SPY put-credit-spread" in output
    assert "Best non-actionable candidate" not in output


def test_openclaw_rejects_unsupported_command(capsys):
    code = checklist_module.build_openclaw_args(SimpleNamespace(openclaw_args=["rm"]))
    output = json.loads(capsys.readouterr().out)

    assert code == 2
    assert output["ok"] is False
    assert output["error"] == "Unsupported command"


def test_openclaw_rejects_unsafe_symbol_input(capsys):
    code = checklist_module.build_openclaw_args(SimpleNamespace(openclaw_args=["scan", "SPY;date"]))
    output = json.loads(capsys.readouterr().out)

    assert code == 2
    assert output["safe_message"] == "That input is not allowed."


def test_openclaw_scan_spy_builds_telegram_safe_args():
    args = checklist_module.build_openclaw_args(SimpleNamespace(openclaw_args=["scan", "SPY"]))

    assert not isinstance(args, int)
    assert args.command == "scan"
    assert args.symbol == "SPY"
    assert args.telegram is True


def test_json_output_schema_is_valid_json(capsys):
    candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    result = _result_for_candidate(candidate, PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings())
    payload, text = scan_machine_response("scan", [result])

    checklist_module.emit_response(SimpleNamespace(json=True, telegram=False), payload, text)
    parsed = json.loads(capsys.readouterr().out)

    assert parsed["ok"] is True
    assert parsed["command"] == "scan"
    assert "summary" in parsed


def test_telegram_output_has_no_rich_or_ansi_markup():
    candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    result = _result_for_candidate(candidate, PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings())
    _, text = scan_machine_response("scan", [result])

    assert "\x1b[" not in text
    assert "[bold" not in text
    assert "╭" not in text


def test_machine_output_does_not_include_env_secrets(monkeypatch):
    monkeypatch.setenv("TASTYTRADE_CLIENT_SECRET", "super-secret-value")
    candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    result = _result_for_candidate(candidate, PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings())
    payload, text = scan_machine_response("scan", [result])
    blob = json.dumps(payload) + text

    assert "super-secret-value" not in blob


def test_monitor_machine_output_includes_action_summary():
    row = monitor_row(monitor_put_spread(), monitor_quotes(), {}, {"SPY": 530}, date(2026, 5, 8))
    row = row.model_copy(update={"status": "WATCH", "action": "Watch - nearing profit target"})
    payload, text = monitor_machine_response([row], PortfolioState(net_liq=50_000, open_positions=1, open_risk=400))

    assert payload["action"]
    assert "Action:" in text
    assert payload["data"]["positions"][0]["action"]
    assert "1 position is on watch but does not require action yet." in text


def test_openclaw_monitor_watch_statuses_are_not_urgent():
    base = monitor_row(monitor_put_spread(), monitor_quotes(), {}, {"SPY": 530}, date(2026, 5, 8))
    iwm = base.model_copy(update={"symbol": "IWM", "status": "WATCH", "action": "Watch - nearing profit target", "threat": "put-side safe (7%)", "pnl": 38.0, "pnl_pct": 0.34, "max_risk": 388.0})
    qqq = base.model_copy(update={"symbol": "QQQ", "status": "WATCH", "action": "Watch - nearing profit target", "threat": "put-side safe (9%)", "pnl": 24.0, "pnl_pct": 0.22, "max_risk": 276.0})
    hold = base.model_copy(update={"symbol": "SPY", "status": "HOLD", "action": "Hold - no action", "threat": "put-side safe (18%)"})
    state = PortfolioState(net_liq=9_025, open_positions=3, open_risk=856)

    payload, text = monitor_machine_response([iwm, qqq, hold], state, Settings(max_portfolio_risk_pct=0.20))

    assert payload["data"]["severity"]["urgent_count"] == 0
    assert payload["data"]["severity"]["watch_count"] == 2
    assert "Monitor: 3 open strategies; 0 urgent, 2 watch" in text
    assert "need attention" not in text
    assert "Action: No urgent action." in text
    assert "Reason: 2 positions are on watch but do not require action yet." in text
    assert "Risk: $856 / $1,805" in text
    assert "IWM: WATCH put-credit-spread" in text
    assert "P/L: +$38 (+34%)" in text


def test_openclaw_monitor_hold_only_reason_is_normal():
    row = monitor_row(monitor_put_spread(), monitor_quotes(), {}, {"SPY": 530}, date(2026, 5, 8))
    row = row.model_copy(update={"status": "HOLD", "action": "Hold - no action"})

    _, text = monitor_machine_response([row], PortfolioState(net_liq=50_000, open_positions=1, open_risk=400), Settings())

    assert "Monitor: 1 open strategies; 0 urgent, 0 watch" in text
    assert "Action: No urgent action." in text
    assert "Reason: All positions are holding normally." in text


def test_openclaw_monitor_urgent_status_describes_urgent_item():
    base = monitor_row(monitor_put_spread(), monitor_quotes(), {}, {"SPY": 530}, date(2026, 5, 8))
    urgent = base.model_copy(update={"symbol": "IWM", "status": "DEFEND", "action": "Defend - short strike threatened", "threat": "short strike breached"})
    watch = base.model_copy(update={"symbol": "QQQ", "status": "WATCH", "action": "Watch - nearing profit target", "threat": "put-side safe (9%)"})

    payload, text = monitor_machine_response([watch, urgent], PortfolioState(net_liq=50_000, open_positions=2, open_risk=750), Settings())

    assert payload["data"]["severity"]["urgent_count"] == 1
    assert payload["action"] == "IWM DEFEND - Defend - short strike threatened"
    assert "Monitor: 2 open strategies; 1 urgent, 1 watch" in text
    assert "Action: IWM DEFEND - Defend - short strike threatened" in text
    assert "Reason: short strike breached" in text


def test_scan_machine_output_includes_legs_risk_entry_and_data_confidence():
    candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    result = _result_for_candidate(candidate, PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings())
    payload, text = scan_machine_response("scan", [result])
    best = payload["data"]["best"]

    assert best["legs"]
    assert best["risk"] is not None
    assert best["entry"]
    assert best["data_confidence"] == "LIVE"
    assert "legs:" in text


def test_existing_symbol_open_strategy_blocks_candidate():
    candidate = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)
    state = PortfolioState(net_liq=50_000, open_positions=1, open_risk=0, open_strategy_symbols=["SPY"])
    decision = check_risk(candidate, state, Settings())
    quality = entry_quality(candidate, decision)

    assert not decision.allowed
    assert "existing open grouped strategy in symbol" in decision.reasons
    assert quality.status == "BLOCK"
    assert watchlist_status(candidate, quality, decision) == "SETUP-BLOCK"
    assert "[EXISTING-POSITION]" in compact_tags(candidate, quality, decision)


def test_existing_symbol_guardrail_does_not_block_unheld_symbol():
    candidate = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)
    state = PortfolioState(net_liq=50_000, open_positions=1, open_risk=0, open_strategy_symbols=["IWM"])
    decision = check_risk(candidate, state, Settings())

    assert decision.allowed
    assert "existing open grouped strategy in symbol" not in decision.reasons


def test_existing_position_block_is_excluded_from_best_actionable_setup():
    settings = Settings()
    blocked_candidate = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)
    pass_candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    pass_candidate.underlying = "QQQ"
    blocked = _result_for_candidate(
        blocked_candidate,
        PortfolioState(net_liq=50_000, open_positions=1, open_risk=0, open_strategy_symbols=["SPY"]),
        settings,
    )
    passed = _result_for_candidate(
        pass_candidate,
        PortfolioState(net_liq=50_000, open_positions=1, open_risk=0, open_strategy_symbols=["SPY"]),
        settings,
    )

    assert blocked.status == "SETUP-BLOCK"
    assert best_existing_position_blocked_setup([blocked, passed]) == blocked
    assert best_actionable_setup([blocked, passed]) == passed


def test_watchlist_footer_moves_to_next_candidate_when_top_setup_has_existing_position(capsys):
    settings = Settings()
    blocked_candidate = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)
    next_candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    next_candidate.underlying = "QQQ"
    blocked = _result_for_candidate(
        blocked_candidate,
        PortfolioState(net_liq=50_000, open_positions=1, open_risk=0, open_strategy_symbols=["SPY"]),
        settings,
    )
    passed = _result_for_candidate(
        next_candidate,
        PortfolioState(net_liq=50_000, open_positions=1, open_risk=0, open_strategy_symbols=["SPY"]),
        settings,
    )

    print_watchlist_results(
        "Manual symbols",
        PortfolioState(net_liq=50_000, open_positions=1, open_risk=0, grouped_strategies=1, open_strategy_symbols=["SPY"]),
        settings,
        [blocked, passed],
        hide_blocked=False,
    )

    output = capsys.readouterr().out
    assert "[EXISTING-POSITION]" in blocked.note
    assert "SPY" in output
    assert "Best setup blocked by existing position: SPY put-credit-spread" in output
    assert "Best actionable setup: QQQ put-credit-spread" in output


def test_single_symbol_scan_candidate_reports_existing_position_block(capsys):
    candidate = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)

    print_candidate_panels(
        [candidate],
        PortfolioState(net_liq=50_000, open_positions=1, open_risk=0, open_strategy_symbols=["SPY"]),
        Settings(),
    )

    output = capsys.readouterr().out
    assert "SETUP-BLOCK | put-credit-spread" in output
    assert "[EXISTING-POSITION]" in output


def test_entry_quality_pass_skinny_and_block_thresholds():
    state = PortfolioState(net_liq=50_000, open_positions=0, open_risk=0)
    settings = Settings()

    good = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)
    skinny = _put_spread_with_credit(0.75, 0.85, 0.10, 0.20)
    blocked = _put_spread_with_credit(0.55, 0.65, 0.10, 0.20)

    assert good.credit_to_width == 0.18
    assert entry_quality(good, check_risk(good, state, settings)).status == "PASS"
    assert skinny.credit_to_width == 0.13
    assert entry_quality(skinny, check_risk(skinny, state, settings)).status == "PASS-BUT-SKINNY"
    assert blocked.credit_to_width == 0.09
    assert entry_quality(blocked, check_risk(blocked, state, settings)).status == "BLOCK"


def test_entry_quality_warns_when_market_width_exceeds_ten_percent_of_credit():
    state = PortfolioState(net_liq=50_000, open_positions=0, open_risk=0)
    settings = Settings()
    candidate = _put_spread_with_credit(1.00, 1.30, 0.20, 0.30)

    quality = entry_quality(candidate, check_risk(candidate, state, settings))

    assert candidate.bid_ask_spread_quality > 0.10
    assert quality.status == "PASS"
    assert quality.warnings == ["wide market"]


def test_liquidity_grades_leg_spread_and_fill_efficiency():
    candidate = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)

    assert round(leg_spread_pct(candidate.legs[0]), 4) == 0.087
    assert leg_liquidity_grade(leg_spread_pct(candidate.legs[0])) == "GOOD"
    assert round(fill_efficiency(candidate), 2) == 0.89
    assert fill_quality(candidate) == "GOOD"


def test_liquidity_blocks_illiquid_leg_and_bad_fill():
    candidate = _put_spread_with_credit(1.00, 2.00, 0.10, 0.90)
    quality = liquidity_quality(candidate, EntryQuality(status="PASS"))

    assert quality.status == "BLOCK"
    assert "[ILLIQUID]" in quality.liquidity_tags
    assert "[BAD-FILL]" in quality.liquidity_tags
    assert quality.fill_quality == "BAD"


def test_liquidity_caution_forces_skinny_with_wide_tag():
    candidate = _put_spread_with_credit(0.50, 0.56, 0.30, 0.36)
    quality = liquidity_quality(candidate, EntryQuality(status="PASS"))

    assert quality.status == "PASS-BUT-SKINNY"
    assert quality.fill_quality == "CAUTION"
    assert "[WIDE]" in quality.liquidity_tags


def test_strict_liquidity_rejects_caution_fill():
    candidate = _put_spread_with_credit(0.50, 0.56, 0.30, 0.36)
    quality = liquidity_quality(candidate, EntryQuality(status="PASS"), strict=True)

    assert quality.status == "BLOCK"
    assert "[BAD-FILL]" in quality.liquidity_tags


def test_verdict_line_maps_status_and_credit_thresholds():
    state = PortfolioState(net_liq=50_000, open_positions=0, open_risk=0)
    settings = Settings()
    candidate = _put_spread_with_credit(0.75, 0.85, 0.10, 0.20)
    quality = entry_quality(candidate, check_risk(candidate, state, settings))

    line = verdict_line(candidate, quality)

    assert "VALID BUT OPTIONAL - premium is thin for risk" in line
    assert "min credit $0.50" in line
    assert "preferred $0.75" in line
    assert "risk at min $450" in line
    assert "ENTRY: WAIT - current credit below preferred" in line


def test_verdict_line_marks_entry_ok_when_credit_meets_preferred():
    state = PortfolioState(net_liq=50_000, open_positions=0, open_risk=0)
    settings = Settings()
    candidate = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)
    quality = entry_quality(candidate, check_risk(candidate, state, settings))

    line = verdict_line(candidate, quality)

    assert "VALID - trade fits risk and quality rules" in line
    assert "ENTRY: OK - credit meets preferred" in line


def test_watchlist_detail_helpers_show_trade_setup_fields():
    candidate = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)
    quality = EntryQuality(status="PASS")

    assert candidate_side_lines(candidate) == ["put side: short 710P / long 705P"]
    assert candidate_breakevens(candidate) == "put 709.10"
    assert candidate_entry_guidance(candidate, quality).startswith("OK - credit $0.90")
    assert "50% profit target" in candidate_management_guidance(candidate)


def test_defined_risk_max_loss_uses_one_side_for_iron_condor():
    exp = date(2026, 5, 29)
    legs = [
        PositionLeg(symbol="SPY  260529P00710000", underlying="SPY", expiration=exp, option_type="put", strike=710, quantity=-1, average_open_price=1.20),
        PositionLeg(symbol="SPY  260529P00705000", underlying="SPY", expiration=exp, option_type="put", strike=705, quantity=1, average_open_price=0.40),
        PositionLeg(symbol="SPY  260529C00750000", underlying="SPY", expiration=exp, option_type="call", strike=750, quantity=-1, average_open_price=1.10),
        PositionLeg(symbol="SPY  260529C00755000", underlying="SPY", expiration=exp, option_type="call", strike=755, quantity=1, average_open_price=0.30),
    ]

    strategies = group_open_strategies(legs)

    assert len(strategies) == 1
    assert strategies[0].strategy == "iron-condor"
    assert strategies[0].net_credit == 160
    assert calculate_defined_risk_max_loss(legs) == 340


def test_group_open_strategies_classifies_credit_spreads_and_strangles():
    exp = date(2026, 5, 29)
    put_spread = [
        PositionLeg(symbol="SPY  260529P00710000", underlying="SPY", expiration=exp, option_type="put", strike=710, quantity=-1, average_open_price=0.90),
        PositionLeg(symbol="SPY  260529P00705000", underlying="SPY", expiration=exp, option_type="put", strike=705, quantity=1, average_open_price=0.20),
    ]
    call_spread = [
        PositionLeg(symbol="QQQ  260529C00450000", underlying="QQQ", expiration=exp, option_type="call", strike=450, quantity=-1, average_open_price=0.80),
        PositionLeg(symbol="QQQ  260529C00455000", underlying="QQQ", expiration=exp, option_type="call", strike=455, quantity=1, average_open_price=0.30),
    ]
    strangle = [
        PositionLeg(symbol="IWM  260529P00190000", underlying="IWM", expiration=exp, option_type="put", strike=190, quantity=-1, average_open_price=1.00),
        PositionLeg(symbol="IWM  260529C00220000", underlying="IWM", expiration=exp, option_type="call", strike=220, quantity=-1, average_open_price=1.10),
    ]

    strategies = group_open_strategies(put_spread + call_spread + strangle)

    by_name = {strategy.strategy: strategy for strategy in strategies}
    assert by_name["put-credit-spread"].max_loss == 430
    assert by_name["call-credit-spread"].max_loss == 450
    assert by_name["short-strangle"].max_loss is None
    assert by_name["short-strangle"].note == "UNDEFINED RISK"


def test_group_open_strategies_marks_unknown_complex_review_required():
    exp = date(2026, 5, 29)
    legs = [
        PositionLeg(symbol="SPY  260529P00710000", underlying="SPY", expiration=exp, option_type="put", strike=710, quantity=-1),
        PositionLeg(symbol="SPY  260529P00705000", underlying="SPY", expiration=exp, option_type="put", strike=705, quantity=1),
        PositionLeg(symbol="SPY  260529P00700000", underlying="SPY", expiration=exp, option_type="put", strike=700, quantity=1),
    ]

    strategies = group_open_strategies(legs)

    assert len(strategies) == 1
    assert strategies[0].strategy == "unknown-complex"
    assert strategies[0].note == "REVIEW REQUIRED"


def test_dte_bucket_labels():
    today = date(2026, 5, 7)

    assert dte_bucket_label(today, today) == "0DTE"
    assert dte_bucket_label(date(2026, 5, 14), today) == "1-7 DTE"
    assert dte_bucket_label(date(2026, 6, 6), today) == "8-30 DTE"
    assert dte_bucket_label(date(2026, 6, 7), today) == "31+ DTE"


def test_bucket_open_strategies_aggregates_grouped_metrics():
    today = date(2026, 5, 7)
    zero_exp = today
    month_exp = date(2026, 5, 29)
    legs = [
        PositionLeg(symbol="SPY  260507P00710000", streamer_symbol=".P710", underlying="SPY", expiration=zero_exp, option_type="put", strike=710, quantity=-1, average_open_price=1.20),
        PositionLeg(symbol="SPY  260507P00705000", streamer_symbol=".P705", underlying="SPY", expiration=zero_exp, option_type="put", strike=705, quantity=1, average_open_price=0.40),
        PositionLeg(symbol="QQQ  260529C00450000", streamer_symbol=".C450", underlying="QQQ", expiration=month_exp, option_type="call", strike=450, quantity=-1, average_open_price=0.80),
        PositionLeg(symbol="QQQ  260529C00455000", streamer_symbol=".C455", underlying="QQQ", expiration=month_exp, option_type="call", strike=455, quantity=1, average_open_price=0.30),
    ]
    strategies = group_open_strategies(legs)
    greeks = {
        ".P710": GreekPoint(delta=-0.20, theta=-0.15),
        ".P705": GreekPoint(delta=-0.10, theta=-0.05),
        ".C450": GreekPoint(delta=0.20, theta=-0.10),
        ".C455": GreekPoint(delta=0.10, theta=-0.03),
    }
    quotes = {
        ".P710": QuotePoint(symbol=".P710", bid=1.10, ask=1.30),
        ".C450": QuotePoint(symbol=".C450", bid=0.70, ask=0.90),
    }

    buckets = {bucket.label: bucket for bucket in bucket_open_strategies(strategies, greeks, quotes, today)}

    assert buckets["0DTE"].grouped_strategies == 1
    assert buckets["0DTE"].defined_risk == 420
    assert buckets["0DTE"].delta == 10
    assert buckets["0DTE"].theta == 10
    assert buckets["0DTE"].short_premium == 120
    assert buckets["8-30 DTE"].grouped_strategies == 1
    assert buckets["8-30 DTE"].defined_risk == 450
    assert buckets["8-30 DTE"].delta == -10
    assert buckets["8-30 DTE"].theta == 7
    assert buckets["8-30 DTE"].short_premium == 80
    assert buckets["1-7 DTE"].grouped_strategies == 0


def test_portfolio_health_blocks_when_open_risk_exceeds_max():
    settings = Settings(max_portfolio_risk_pct=0.20)
    state = PortfolioState(net_liq=3_000, open_positions=1, open_risk=700)

    classified = classify_portfolio_health(state, settings)

    assert classified.health_status == "BLOCK NEW RISK"
    assert "open risk exceeds configured portfolio max risk" in classified.health_warnings


def test_portfolio_health_warns_for_position_count_and_negative_theta():
    settings = Settings(max_open_positions=2)
    state = PortfolioState(
        net_liq=10_000,
        open_positions=3,
        open_risk=100,
        portfolio_theta=-1.25,
        raw_option_legs=10,
        grouped_strategies=3,
        undefined_risk_count=1,
        review_required_count=1,
    )

    classified = classify_portfolio_health(state, settings)

    assert classified.health_status == "CAUTION"
    assert "position count exceeds configured max" in classified.health_warnings
    assert "theta is low or negative for premium selling" in classified.health_warnings
    assert "undefined-risk strategy present" in classified.health_warnings
    assert "complex strategy requires review" in classified.health_warnings


def test_portfolio_health_uses_0dte_theta_warning_when_dominant():
    settings = Settings()
    state = PortfolioState(
        net_liq=10_000,
        open_positions=2,
        open_risk=100,
        portfolio_theta=-100,
        expiry_buckets=[
            PortfolioBucket(label="0DTE", grouped_strategies=1, theta=-90),
            PortfolioBucket(label="31+ DTE", grouped_strategies=1, theta=-10),
        ],
    )

    classified = classify_portfolio_health(state, settings)

    assert "0DTE position dominates portfolio theta" in classified.health_warnings
    assert "theta is low or negative for premium selling" not in classified.health_warnings


def test_portfolio_health_keeps_generic_theta_warning_when_non_0dte_negative():
    settings = Settings()
    state = PortfolioState(
        net_liq=10_000,
        open_positions=2,
        open_risk=100,
        portfolio_theta=-100,
        expiry_buckets=[
            PortfolioBucket(label="0DTE", grouped_strategies=1, theta=-20),
            PortfolioBucket(label="31+ DTE", grouped_strategies=1, theta=-80),
        ],
    )

    classified = classify_portfolio_health(state, settings)

    assert "theta is low or negative for premium selling" in classified.health_warnings
    assert "0DTE position dominates portfolio theta" not in classified.health_warnings


def test_risk_decision_warns_when_trade_increases_concentrated_delta():
    exp = date(2026, 5, 29)
    settings = Settings(max_abs_delta_exposure=100)
    state = PortfolioState(net_liq=50_000, open_positions=0, open_risk=0, portfolio_delta=80)
    candidate = StrategyCandidate(
        strategy=StrategyType.CALL_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=22,
        legs=[
            OptionLeg(role="short_call", occ_symbol="SPY  260529C00710000", streamer_symbol=".C710", option_type="call", strike=710, expiration=exp, quantity=-1, delta=-0.4, quote=QuotePoint(symbol=".C710", bid=1.10, ask=1.20)),
            OptionLeg(role="long_call", occ_symbol="SPY  260529C00715000", streamer_symbol=".C715", option_type="call", strike=715, expiration=exp, quantity=1, delta=0.1, quote=QuotePoint(symbol=".C715", bid=0.20, ask=0.30)),
        ],
    )

    decision = check_risk(candidate, state, settings)

    assert decision.allowed
    assert "new trade increases concentrated directional delta" in decision.warnings


def test_resolve_symbols_dedupes_manual_symbols_and_skips_option_symbols():
    symbols = asyncio.run(resolve_symbols(["SPY", "spy", "SPY  260529P00710000", "QQQ"]))

    assert symbols == ["SPY", "QQQ"]


def test_limited_symbols_reports_truncation_and_zero_unlimited():
    symbols = [f"S{i}" for i in range(30)]

    limited, message = limited_symbols(symbols, 25)
    unlimited, unlimited_message = limited_symbols(symbols, 0)

    assert len(limited) == 25
    assert message == "Watchlist has 30 symbols; scanning first 25 due to --max-symbols 25"
    assert len(unlimited) == 30
    assert unlimited_message == "Watchlist has 30 symbols; scanning all 30 (--max-symbols 0)"


def test_watchlist_ivr_prefilter_skips_symbols_below_min_before_scan():
    passed, skipped = prefilter_symbols_by_ivr(
        ["LOW", "HIGH"],
        {"LOW": 12.0, "HIGH": 31.0},
        min_ivr=20,
        include_no_ivr=False,
    )

    assert passed == ["HIGH"]
    assert [result.symbol for result in skipped] == ["LOW"]
    assert skipped[0].note.startswith("[LOW-IVR]")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("0.317835671", 31.78), (0.36, 36), (0, 0), (1, 100), ("1.013", 101.3), ("-0.02", -2)],
)
def test_ivr_metric_fraction_is_reported_on_percent_scale(raw, expected):
    metric = SimpleNamespace(tos_implied_volatility_index_rank=raw)

    assert _ivr_from_metric(metric) == expected


def test_ivr_metric_uses_tos_rank_over_other_ranks():
    metric = SimpleNamespace(
        tw_implied_volatility_index_rank=0.387932321,
        tos_implied_volatility_index_rank=0.317835671,
        implied_volatility_index_rank="0.387932321",
    )

    assert _ivr_from_metric(metric) == 31.78


def test_ivr_metric_does_not_fall_back_when_tos_rank_is_missing():
    metric = SimpleNamespace(
        tw_implied_volatility_index_rank=0.387932321,
        tos_implied_volatility_index_rank=None,
        implied_volatility_index_rank="0.387932321",
    )

    assert _ivr_from_metric(metric) is None


def test_low_ivr_symbols_are_not_sent_to_full_scan():
    symbols = ["LOW", "HIGH"]
    passed, skipped = prefilter_symbols_by_ivr(
        symbols,
        {"LOW": 10.0, "HIGH": 35.0},
        min_ivr=20,
        include_no_ivr=False,
    )
    scanned_symbols = list(passed)

    assert "LOW" not in scanned_symbols
    assert scanned_symbols == ["HIGH"]
    assert skipped[0].symbol == "LOW"


def test_watchlist_prefilter_does_not_scan_low_ivr_symbols(monkeypatch, capsys):
    scanned: list[str] = []

    async def fake_collect_ivrs(session, symbols):
        return {"LOW": 10.0, "HIGH": 35.0}

    async def fake_live_portfolio_state(session, settings, account, quote_timeout):
        return PortfolioState(net_liq=50_000, open_positions=0, open_risk=0)

    async def fake_evaluate_symbol_scan(session, symbol, *args, **kwargs):
        scanned.append(symbol)
        return SymbolScanResult(symbol=symbol, status="PASS", strategy="iron-condor", ivr=35.0)

    monkeypatch.setattr(checklist_module, "make_session", lambda settings: object())
    monkeypatch.setattr(checklist_module, "collect_ivrs", fake_collect_ivrs)
    monkeypatch.setattr(checklist_module, "live_portfolio_state", fake_live_portfolio_state)
    monkeypatch.setattr(checklist_module, "evaluate_symbol_scan", fake_evaluate_symbol_scan)
    args = SimpleNamespace(
        symbols=["LOW", "HIGH"],
        watchlist=None,
        max_symbols=0,
        debug=False,
        account=None,
        quote_timeout=0,
        dte_min=35,
        dte_max=55,
        target_dte=45,
        expiration_cycle="monthly",
        width="auto",
        target_delta=0.20,
        greeks_timeout=0,
        strict_liquidity=False,
        hide_blocked=False,
        include_blocked=False,
        expand_all=False,
        min_ivr=20,
        preferred_ivr=30,
        show_ivr=True,
        include_no_ivr=False,
    )

    asyncio.run(scan_watchlist(args))

    assert scanned == ["HIGH"]
    assert "LOW" not in scanned
    assert "IVR filter >= 20 removed 1" in capsys.readouterr().out


def test_missing_ivr_symbols_are_skipped_by_default():
    passed, skipped = prefilter_symbols_by_ivr(["NOIVR"], {"NOIVR": None}, min_ivr=20, include_no_ivr=False)

    assert passed == []
    assert skipped[0].note == "[NO-IVR]"


def test_include_no_ivr_allows_missing_ivr_symbols_through():
    passed, skipped = prefilter_symbols_by_ivr(["NOIVR"], {"NOIVR": None}, min_ivr=20, include_no_ivr=True)

    assert passed == ["NOIVR"]
    assert skipped == []


def test_min_ivr_zero_disables_ivr_filtering():
    passed, skipped = prefilter_symbols_by_ivr(
        ["LOW", "NOIVR"],
        {"LOW": 1.0, "NOIVR": None},
        min_ivr=0,
        include_no_ivr=False,
    )

    assert passed == ["LOW", "NOIVR"]
    assert skipped == []


def option_with_expiration_type(expiration_type: str | None):
    return SimpleNamespace(expiration_type=expiration_type, option_chain_type="Standard")


def test_monthly_mode_does_not_select_fourth_friday_weekly_expiry():
    today = date(2026, 5, 8)
    chain = {
        date(2026, 6, 19): [option_with_expiration_type("Regular")],
        date(2026, 6, 26): [option_with_expiration_type("Weekly")],
    }

    selected = select_target_expiration(chain, today, dte_min=35, dte_max=55, target_dte=45, expiration_cycle="monthly")

    assert selected is not None
    assert selected.expiration == date(2026, 6, 19)
    assert selected.dte == 42
    assert selected.target_dte == 45
    assert selected.cycle == "monthly"


def test_monthly_mode_selects_regular_monthly_closest_to_target_dte():
    today = date(2026, 5, 8)
    chain = {
        date(2026, 6, 19): [option_with_expiration_type("Regular")],
        date(2026, 7, 17): [option_with_expiration_type("Regular")],
        date(2026, 6, 26): [option_with_expiration_type("Weekly")],
    }

    selected = select_target_expiration(chain, today, dte_min=35, dte_max=75, target_dte=70, expiration_cycle="monthly")

    assert selected is not None
    assert selected.expiration == date(2026, 7, 17)
    assert selected.dte == 70


def test_monthly_mode_does_not_treat_quarterly_standard_chain_as_monthly():
    today = date(2026, 5, 12)
    chain = {
        date(2026, 6, 18): [option_with_expiration_type("Regular")],
        date(2026, 6, 30): [option_with_expiration_type("Quarterly")],
    }

    selected = select_target_expiration(chain, today, dte_min=35, dte_max=55, target_dte=45, expiration_cycle="monthly")

    assert selected is not None
    assert selected.expiration == date(2026, 6, 18)


def test_any_mode_preserves_closest_expiration_behavior():
    today = date(2026, 5, 8)
    chain = {
        date(2026, 6, 19): [option_with_expiration_type("Regular")],
        date(2026, 6, 26): [option_with_expiration_type("Weekly")],
    }

    selected = select_target_expiration(chain, today, dte_min=35, dte_max=55, target_dte=49, expiration_cycle="any")

    assert selected is not None
    assert selected.expiration == date(2026, 6, 26)
    assert selected.cycle == "weekly"


def test_weekly_mode_excludes_regular_monthly_expiries():
    today = date(2026, 5, 8)
    chain = {
        date(2026, 6, 19): [option_with_expiration_type("Regular")],
        date(2026, 6, 26): [option_with_expiration_type("Weekly")],
    }

    selected = select_target_expiration(chain, today, dte_min=35, dte_max=55, target_dte=42, expiration_cycle="weekly")

    assert selected is not None
    assert selected.expiration == date(2026, 6, 26)
    assert selected.cycle == "weekly"


def test_select_target_expiration_returns_none_without_expiration_in_window():
    today = date(2026, 5, 8)
    expirations = {date(2026, 5, 29), date(2026, 7, 17)}

    assert select_target_expiration(expirations, today, dte_min=35, dte_max=55, target_dte=45, expiration_cycle="any") is None


def test_monthly_scan_returns_no_monthly_exp_when_no_monthly_expiry_in_range(monkeypatch):
    from tastytrade import instruments

    async def fake_get_option_chain(session, symbol):
        today = date.today()
        return {
            today + timedelta(days=45): [option_with_expiration_type("Weekly")],
            today + timedelta(days=90): [option_with_expiration_type("Regular")],
        }

    monkeypatch.setattr(instruments, "get_option_chain", fake_get_option_chain)
    result = asyncio.run(
        evaluate_symbol_scan(
            session=object(),
            symbol="SPY",
            state=PortfolioState(net_liq=25_000, open_positions=0, open_risk=0),
            settings=Settings(),
            dte_min=35,
            dte_max=55,
            target_dte=45,
            expiration_cycle="monthly",
            width_arg="auto",
            target_delta=0.20,
            greeks_timeout=0,
            quote_timeout=0,
        )
    )

    assert result.status == "NO-TRADE"
    assert "[NO-MONTHLY-EXP]" in result.note


def test_market_data_status_prints_concise_warning_without_raw_exception(capsys):
    status = MarketDataStatus()
    status.mark_quotes_unavailable(TimeoutError("ReadTimeout"))
    print_data_quality(status)

    output = capsys.readouterr().out
    assert "Market data: DXLink timeout; using REST fallback where available." in output
    assert "DXLink quotes: unavailable" in output
    assert "Fallback: REST / cached / partial" in output
    assert "ReadTimeout" not in output


def test_market_data_status_debug_includes_raw_exception(capsys):
    status = MarketDataStatus(debug=True)
    status.mark_greeks_unavailable(TimeoutError("ReadTimeout"))
    print_data_quality(status)

    output = capsys.readouterr().out
    assert "DXLink greeks unavailable: TimeoutError: ReadTimeout" in output


def test_collect_quotes_retries_transient_dxlink_open_failure(monkeypatch):
    import tastytrade

    class FakeQuoteStreamer:
        attempts = 0

        def __init__(self, session):
            self.session = session

        async def __aenter__(self):
            type(self).attempts += 1
            if type(self).attempts == 1:
                raise TimeoutError("open timed out")
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def subscribe(self, event_type, symbols):
            self.symbols = symbols

        async def get_event(self, event_type):
            return SimpleNamespace(event_symbol=".SPY", bid_price=1.0, ask_price=1.2, price=1.1)

    monkeypatch.setattr(tastytrade, "DXLinkStreamer", FakeQuoteStreamer)
    status = MarketDataStatus(debug=True)

    quotes = asyncio.run(collect_quotes(object(), [".SPY"], timeout=0.1, data_status=status))

    assert FakeQuoteStreamer.attempts == 2
    assert quotes[".SPY"].bid == 1.0
    assert status.dxlink_quotes_available


def test_collect_greeks_retries_transient_dxlink_open_failure(monkeypatch):
    import tastytrade

    class FakeGreekStreamer:
        attempts = 0

        def __init__(self, session):
            self.session = session

        async def __aenter__(self):
            type(self).attempts += 1
            if type(self).attempts == 1:
                raise TimeoutError("open timed out")
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def subscribe(self, event_type, symbols):
            self.symbols = symbols

        async def get_event(self, event_type):
            return SimpleNamespace(event_symbol=".SPY", delta=0.2, theta=-0.01)

    monkeypatch.setattr(tastytrade, "DXLinkStreamer", FakeGreekStreamer)
    status = MarketDataStatus(debug=True)

    greeks = asyncio.run(collect_greek_points(object(), [".SPY"], timeout=0.1, data_status=status))

    assert FakeGreekStreamer.attempts == 2
    assert greeks[".SPY"].delta == 0.2
    assert status.dxlink_greeks_available


def test_scan_market_data_reuses_one_dxlink_stream_for_greeks_and_quotes(monkeypatch):
    import tastytrade

    exp = date(2026, 6, 19)
    options = [
        ChainOption(occ_symbol="P94", streamer_symbol=".P94", option_type="put", strike=94, expiration=exp),
        ChainOption(occ_symbol="P95", streamer_symbol=".P95", option_type="put", strike=95, expiration=exp),
        ChainOption(occ_symbol="C105", streamer_symbol=".C105", option_type="call", strike=105, expiration=exp),
        ChainOption(occ_symbol="C106", streamer_symbol=".C106", option_type="call", strike=106, expiration=exp),
    ]

    class FakeScanStreamer:
        attempts = 0
        subscriptions: list[str] = []

        def __init__(self, session):
            self.session = session
            self.greeks = iter([
                SimpleNamespace(event_symbol=".P94", delta=-0.1, theta=-0.01),
                SimpleNamespace(event_symbol=".P95", delta=-0.2, theta=-0.02),
                SimpleNamespace(event_symbol=".C105", delta=0.2, theta=-0.02),
                SimpleNamespace(event_symbol=".C106", delta=0.1, theta=-0.01),
            ])
            self.quotes = iter([
                SimpleNamespace(event_symbol=".P94", bid=0.40, ask=0.50, price=0.45),
                SimpleNamespace(event_symbol=".P95", bid=1.00, ask=1.10, price=1.05),
                SimpleNamespace(event_symbol=".C105", bid=1.00, ask=1.10, price=1.05),
                SimpleNamespace(event_symbol=".C106", bid=0.40, ask=0.50, price=0.45),
            ])

        async def __aenter__(self):
            type(self).attempts += 1
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def subscribe(self, event_type, symbols):
            type(self).subscriptions.append(event_type.__name__)

        async def get_event(self, event_type):
            if event_type.__name__ == "Greeks":
                return next(self.greeks)
            return next(self.quotes)

    monkeypatch.setattr(tastytrade, "DXLinkStreamer", FakeScanStreamer)
    status = MarketDataStatus(debug=True)

    greeks, quotes = asyncio.run(
        collect_scan_market_data(
            object(),
            "SPY",
            exp,
            37,
            options,
            [1.0],
            0.20,
            0.1,
            0.1,
            status,
        )
    )

    assert FakeScanStreamer.attempts == 1
    assert FakeScanStreamer.subscriptions == ["Greeks", "Quote"]
    assert greeks[".P95"] == -0.2
    assert set(quotes) == {".P94", ".P95", ".C105", ".C106"}
    assert status.dxlink_greeks_available
    assert status.dxlink_quotes_available


def test_snapshot_cache_returns_only_fresh_data():
    cache = MarketDataSnapshotCache()
    cache.store_quote(".SPY", QuotePoint(symbol=".SPY", bid=1.0, ask=1.2))
    cache.store_greeks(".SPY", GreekPoint(delta=0.2, theta=-0.01))

    assert cache.get_fresh_quote(".SPY", 30) is not None
    assert cache.get_fresh_greeks(".SPY", 120) is not None

    cache.quotes_by_symbol[".SPY"].received_at = time.time() - 31
    cache.greeks_by_symbol[".SPY"].received_at = time.time() - 121

    assert cache.get_fresh_quote(".SPY", 30) is None
    assert cache.get_fresh_greeks(".SPY", 120) is None


def test_dxlink_subscriptions_are_chunked_and_use_streamer_symbols():
    class FakeStreamer:
        def __init__(self):
            self.subscriptions: list[list[str]] = []
            self.events = iter([
                SimpleNamespace(event_symbol=".OPT1", bid_price=1.0, ask_price=1.2, price=1.1),
                SimpleNamespace(event_symbol=".OPT2", bid_price=1.1, ask_price=1.3, price=1.2),
                SimpleNamespace(event_symbol=".OPT3", bid_price=1.2, ask_price=1.4, price=1.3),
            ])

        async def subscribe(self, event_type, symbols):
            self.subscriptions.append(list(symbols))

        async def get_event(self, event_type):
            return next(self.events)

    streamer = FakeStreamer()
    status = MarketDataStatus(debug_dxlink=True)
    cache = MarketDataSnapshotCache()
    client = DXLinkScanMarketData(streamer, cache, status, chunk_size=2, retry_chunk_size=1, quote_timeout_seconds=0.1)

    asyncio.run(client.collect_quotes([".OPT1", ".OPT2", ".OPT3"]))

    assert streamer.subscriptions[:2] == [[".OPT1", ".OPT2"], [".OPT3"]]
    assert set(cache.quotes_by_symbol) == {".OPT1", ".OPT2", ".OPT3"}
    assert "Quote sample subscription symbols: .OPT1, .OPT2, .OPT3" in "\n".join(status.debug_lines)


def test_stale_quotes_and_greeks_block_pass():
    candidate = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)
    cache = MarketDataSnapshotCache()
    for leg in candidate.legs:
        cache.store_quote(leg.streamer_symbol, leg.quote)
        cache.store_greeks(leg.streamer_symbol, GreekPoint(delta=leg.delta or 0.0))
        cache.quotes_by_symbol[leg.streamer_symbol].received_at = time.time() - 31
        cache.greeks_by_symbol[leg.streamer_symbol].received_at = time.time() - 121

    annotate_candidate_market_data(candidate, cache, max_quote_age_seconds=30, max_greek_age_seconds=120)
    quality = scored_entry_quality(candidate, check_risk(candidate, PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings()))

    assert candidate.data_confidence == "STALE"
    assert quality.status == "BLOCK"
    assert "[STALE-DATA]" in quality.liquidity_tags


def test_missing_market_data_blocks_pass():
    candidate = _put_spread_with_credit(1.10, 1.20, 0.20, 0.30)
    cache = MarketDataSnapshotCache()
    cache.store_quote(candidate.legs[0].streamer_symbol, candidate.legs[0].quote)
    cache.store_greeks(candidate.legs[0].streamer_symbol, GreekPoint(delta=candidate.legs[0].delta or 0.0))

    annotate_candidate_market_data(candidate, cache, max_quote_age_seconds=30, max_greek_age_seconds=120)
    quality = scored_entry_quality(candidate, check_risk(candidate, PortfolioState(net_liq=50_000, open_positions=0, open_risk=0), Settings()))

    assert candidate.data_confidence == "MISSING"
    assert quality.status == "BLOCK"
    assert "[MISSING-DATA]" in quality.liquidity_tags


def test_fallback_data_is_not_best_actionable_by_default():
    fallback_candidate = _put_spread_with_credit(1.10, 1.11, 0.20, 0.21)
    fallback_candidate.data_confidence = "FALLBACK"
    live_candidate = _put_spread_with_credit(1.00, 1.01, 0.20, 0.21)
    live_candidate.underlying = "QQQ"
    state = PortfolioState(net_liq=50_000, open_positions=0, open_risk=0)
    fallback_result = _result_for_candidate(fallback_candidate, state, Settings())
    fallback_quality = scored_entry_quality(fallback_candidate, fallback_result.decision)
    fallback_result.status = watchlist_status(fallback_candidate, fallback_quality, fallback_result.decision)
    fallback_result.quality = fallback_quality
    live_result = _result_for_candidate(live_candidate, state, Settings())

    assert fallback_result.status == "PASS-BUT-CONFIRM"
    assert best_actionable_setup([fallback_result]) is None
    assert best_actionable_setup([fallback_result, live_result]) == live_result
    assert best_actionable_setup([fallback_result], allow_fallback_actionable=True) is None


def test_watchlist_scan_reuses_one_streamer(monkeypatch, capsys):
    import tastytrade

    class FakeSession:
        pass

    class FakeStreamer:
        opened = 0

        def __init__(self, session):
            self.session = session

        async def __aenter__(self):
            type(self).opened += 1
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    seen_market_data = []

    async def fake_collect_ivrs(session, symbols):
        return {symbol: 35.0 for symbol in symbols}

    async def fake_live_portfolio_state(session, settings, account, quote_timeout):
        return PortfolioState(net_liq=50_000, open_positions=0, open_risk=0)

    async def fake_evaluate_symbol_scan(session, symbol, *args, **kwargs):
        seen_market_data.append(kwargs.get("market_data"))
        return SymbolScanResult(symbol=symbol, status="NO-TRADE")

    monkeypatch.setattr(tastytrade, "DXLinkStreamer", FakeStreamer)
    monkeypatch.setattr(checklist_module, "make_session", lambda settings: FakeSession())
    monkeypatch.setattr(checklist_module, "collect_ivrs", fake_collect_ivrs)
    monkeypatch.setattr(checklist_module, "live_portfolio_state", fake_live_portfolio_state)
    monkeypatch.setattr(checklist_module, "evaluate_symbol_scan", fake_evaluate_symbol_scan)
    args = SimpleNamespace(
        symbols=["SPY", "QQQ"],
        watchlist=None,
        max_symbols=0,
        debug=False,
        debug_dxlink=True,
        account=None,
        quote_timeout=0,
        dte_min=35,
        dte_max=55,
        target_dte=45,
        expiration_cycle="monthly",
        width="auto",
        target_delta=0.20,
        greeks_timeout=0,
        dxlink_chunk_size=50,
        dxlink_greek_timeout_seconds=0,
        dxlink_quote_timeout_seconds=0,
        max_quote_age_seconds=30,
        max_greek_age_seconds=120,
        require_live_data=False,
        allow_fallback_actionable=False,
        strict_liquidity=False,
        hide_blocked=False,
        include_blocked=False,
        expand_all=False,
        min_ivr=20,
        preferred_ivr=30,
        show_ivr=True,
        include_no_ivr=False,
    )

    asyncio.run(scan_watchlist(args))

    assert FakeStreamer.opened == 1
    assert len(seen_market_data) == 2
    assert seen_market_data[0] is seen_market_data[1]
    assert "DXLink streamer connection opened once for scan-watchlist" in capsys.readouterr().out


def test_watchlist_scan_continues_when_one_symbol_has_no_greeks(monkeypatch):
    from tastytrade import instruments

    exp = date.today() + timedelta(days=45)
    options = [
        SimpleNamespace(
            streamer_symbol=".SPY260619P00095000",
            symbol="SPY   260619P00095000",
            strike_price=95,
            option_type="Put",
            expiration_type="Regular",
            option_chain_type="Standard",
        ),
        SimpleNamespace(
            streamer_symbol=".SPY260619P00094000",
            symbol="SPY   260619P00094000",
            strike_price=94,
            option_type="Put",
            expiration_type="Regular",
            option_chain_type="Standard",
        ),
    ]

    async def fake_get_option_chain(session, symbol):
        return {exp: options}

    class FakeMarketData:
        def __init__(self):
            self.cache = MarketDataSnapshotCache()

        async def collect_greeks(self, symbols):
            return None

        async def collect_quotes(self, symbols):
            return None

    monkeypatch.setattr(instruments, "get_option_chain", fake_get_option_chain)

    result = asyncio.run(
        evaluate_symbol_scan(
            session=object(),
            symbol="SPY",
            state=PortfolioState(net_liq=50_000, open_positions=0, open_risk=0),
            settings=Settings(),
            dte_min=1,
            dte_max=200,
            target_dte=45,
            expiration_cycle="monthly",
            width_arg="auto",
            target_delta=0.20,
            greeks_timeout=0,
            quote_timeout=0,
            market_data=FakeMarketData(),
        )
    )

    assert result.status == "NO-TRADE"
    assert result.note == "[NO-DATA] no greeks"


def test_symbol_results_rank_pass_skinny_no_trade_block():
    results = [
        SymbolScanResult(symbol="D", status="SETUP-BLOCK"),
        SymbolScanResult(symbol="B", status="PASS-BUT-SKINNY", credit_to_width=0.13),
        SymbolScanResult(symbol="A", status="PASS", credit_to_width=0.18),
        SymbolScanResult(symbol="C", status="NO-TRADE"),
        SymbolScanResult(symbol="E", status="PORTFOLIO-BLOCK"),
    ]

    assert [result.symbol for result in sort_symbol_results(results)] == ["A", "B", "E", "D", "C"]


def test_watchlist_status_separates_portfolio_and_setup_blocks():
    portfolio_decision = RiskDecision(allowed=False, reasons=["portfolio health blocks new risk"])
    setup_decision = RiskDecision(allowed=False, reasons=["no positive natural credit"])

    assert watchlist_status(None, None, portfolio_decision) == "PORTFOLIO-BLOCK"
    assert watchlist_status(None, None, setup_decision) == "SETUP-BLOCK"


def test_watchlist_status_liquidity_blocks_take_precedence_over_portfolio_blocks():
    decision = RiskDecision(allowed=False, reasons=["portfolio health blocks new risk"])
    quality = EntryQuality(status="BLOCK", liquidity_tags=["[ILLIQUID]"])

    assert watchlist_status(None, quality, decision) == "SETUP-BLOCK"


def test_quality_if_portfolio_risk_allowed_ignores_only_portfolio_blockers():
    exp = date(2026, 6, 19)
    candidate = StrategyCandidate(
        strategy=StrategyType.PUT_CREDIT_SPREAD,
        underlying="SPY",
        expiration=exp,
        dte=42,
        legs=[
            OptionLeg(role="short_put", occ_symbol="SPY P1", streamer_symbol=".P1", option_type="put", strike=500, expiration=exp, quantity=-1, delta=-0.2, quote=QuotePoint(symbol=".P1", bid=1.1, ask=1.2)),
            OptionLeg(role="long_put", occ_symbol="SPY P2", streamer_symbol=".P2", option_type="put", strike=495, expiration=exp, quantity=1, delta=-0.1, quote=QuotePoint(symbol=".P2", bid=0.24, ask=0.26)),
        ],
    )
    result = SymbolScanResult(
        symbol="SPY",
        status="PORTFOLIO-BLOCK",
        candidate=candidate,
        decision=RiskDecision(allowed=False, reasons=["portfolio risk $900 > $800 limit"]),
    )

    assert quality_if_portfolio_risk_allowed(result).status == "PASS"


def test_main_no_trade_reason_uses_dominant_block_type():
    results = [
        SymbolScanResult(symbol="A", status="PORTFOLIO-BLOCK"),
        SymbolScanResult(symbol="B", status="PORTFOLIO-BLOCK"),
        SymbolScanResult(symbol="C", status="SETUP-BLOCK"),
    ]

    assert main_no_trade_reason(results) == "portfolio risk guardrails"


def test_portfolio_scan_notes_adds_single_new_risk_reason():
    state = PortfolioState(net_liq=10_000, open_positions=1, open_risk=900, health_status="HEALTHY")
    results = [SymbolScanResult(symbol="SPY", status="PORTFOLIO-BLOCK")]

    assert portfolio_scan_notes(state, results) == ["adding new risk would exceed portfolio limit"]


def monitor_put_spread(expiration=date(2026, 6, 19), credit=1.00):
    legs = [
        PositionLeg(symbol="SPY  260619P00500000", streamer_symbol=".SPY500P", underlying="SPY", expiration=expiration, option_type="put", strike=500, quantity=-1, average_open_price=credit + 0.20),
        PositionLeg(symbol="SPY  260619P00495000", streamer_symbol=".SPY495P", underlying="SPY", expiration=expiration, option_type="put", strike=495, quantity=1, average_open_price=0.20),
    ]
    return group_open_strategies(legs)[0]


def monitor_quotes(short_bid=0.45, short_ask=0.50, long_bid=0.05, long_ask=0.10):
    return {
        ".SPY500P": QuotePoint(symbol=".SPY500P", bid=short_bid, ask=short_ask),
        ".SPY495P": QuotePoint(symbol=".SPY495P", bid=long_bid, ask=long_ask),
    }


def test_grouped_put_credit_spread_monitor_status_hold():
    row = monitor_row(
        monitor_put_spread(),
        monitor_quotes(short_bid=0.88, short_ask=0.92, long_bid=0.18, long_ask=0.22),
        {},
        {"SPY": 530},
        date(2026, 5, 8),
        proximity_pct=0.02,
    )

    assert row.status == "HOLD"
    assert row.pnl_pct == 0.3
    assert row.threat.startswith("put-side safe")
    assert pnl_text(row) == "+$30 (+30%)"


def test_spread_at_half_max_profit_becomes_take_profit():
    row = monitor_row(monitor_put_spread(), monitor_quotes(), {}, {"SPY": 530}, date(2026, 5, 8))

    assert row.status == "TAKE PROFIT"
    assert "[PROFIT]" in row.tags


def test_dte_zero_becomes_expiry_risk():
    row = monitor_row(
        monitor_put_spread(expiration=date(2026, 5, 8)),
        monitor_quotes(),
        {},
        {"SPY": 530},
        date(2026, 5, 8),
    )

    assert row.status == "EXPIRY RISK"
    assert "[0DTE]" in row.tags


def test_threatened_short_strike_becomes_defend():
    row = monitor_row(monitor_put_spread(), monitor_quotes(), {}, {"SPY": 501}, date(2026, 5, 8), proximity_pct=0.02)

    assert row.status == "DEFEND"
    assert row.threat.startswith("lower-side threatened")


def test_unknown_complex_becomes_review():
    exp = date(2026, 6, 19)
    legs = [
        PositionLeg(symbol="SPY  260619P00500000", streamer_symbol=".P500", underlying="SPY", expiration=exp, option_type="put", strike=500, quantity=-1, average_open_price=1.0),
        PositionLeg(symbol="SPY  260619P00495000", streamer_symbol=".P495", underlying="SPY", expiration=exp, option_type="put", strike=495, quantity=1, average_open_price=0.2),
        PositionLeg(symbol="SPY  260619P00490000", streamer_symbol=".P490", underlying="SPY", expiration=exp, option_type="put", strike=490, quantity=1, average_open_price=0.1),
    ]
    row = monitor_row(group_open_strategies(legs)[0], {}, {}, {"SPY": 530}, date(2026, 5, 8))

    assert row.status == "REVIEW"
    assert row.pnl_pct is None


def test_unknown_entry_credit_does_not_invent_pnl_percent():
    exp = date(2026, 6, 19)
    legs = [
        PositionLeg(symbol="SPY  260619P00500000", streamer_symbol=".SPY500P", underlying="SPY", expiration=exp, option_type="put", strike=500, quantity=-1),
        PositionLeg(symbol="SPY  260619P00495000", streamer_symbol=".SPY495P", underlying="SPY", expiration=exp, option_type="put", strike=495, quantity=1),
    ]
    row = monitor_row(group_open_strategies(legs)[0], monitor_quotes(), {}, {"SPY": 530}, date(2026, 5, 8))

    assert row.entry_credit is None
    assert row.pnl is None
    assert row.pnl_pct is None
    assert "[UNKNOWN-CREDIT]" in row.tags


def test_only_alerts_hides_hold_rows(capsys):
    hold = monitor_row(
        monitor_put_spread(),
        monitor_quotes(short_bid=0.70, short_ask=0.75, long_bid=0.20, long_ask=0.25),
        {},
        {"SPY": 530},
        date(2026, 5, 8),
    )
    alert = monitor_row(monitor_put_spread(), monitor_quotes(), {}, {"SPY": 530}, date(2026, 5, 8))
    print_monitor_plain(
        [hold, alert],
        PortfolioState(net_liq=10_000, open_positions=2, open_risk=800, grouped_strategies=2),
        Settings(),
        include_legs=False,
        only_alerts=True,
    )

    output = capsys.readouterr().out
    assert "TAKE PROFIT" in output
    assert "HOLD |" not in output


def test_monitor_rows_rank_by_requested_urgency():
    statuses = ["HOLD", "TAKE PROFIT", "WATCH", "DEFEND", "EXPIRY RISK"]

    assert sorted(statuses, key=monitor_result_rank) == ["EXPIRY RISK", "DEFEND", "WATCH", "TAKE PROFIT", "HOLD"]


def sample_journal_trade(trade_id="T1", symbol="SPY", strategy="put-credit-spread", pnl=50.0, status="CLOSED"):
    return JournalTrade(
        trade_id=trade_id,
        opened_at="2026-05-01",
        closed_at="2026-05-08" if status != "OPEN" else None,
        symbol=symbol,
        strategy_type=strategy,
        expiration="2026-06-19",
        dte_at_entry=49,
        quantity=1,
        strikes="500/495P",
        entry_credit=1.0,
        exit_debit=0.5 if pnl is not None else None,
        max_risk=400.0,
        realised_pnl=pnl,
        pnl_pct_of_max=(pnl / 400.0) if pnl is not None else None,
        winner=None if pnl is None else pnl > 0,
        status=status,
    )


def sample_spx_0dte_trade(
    trade_id,
    opened_at,
    pnl,
    dte=0,
    expiration=None,
    symbol="SPX",
    account=None,
    strategy="put-credit-spread",
    leg_count=2,
):
    trade_date = opened_at[:10]
    return replace(
        sample_journal_trade(trade_id=trade_id, symbol=symbol, pnl=pnl),
        opened_at=opened_at,
        closed_at=trade_date if pnl is not None else None,
        expiration=expiration or trade_date,
        dte_at_entry=dte,
        source_account=account,
        winner=None if pnl is None else pnl > 0,
        pnl_pct_of_max=None if pnl is None else pnl / 400.0,
        exit_debit=None if pnl is None else 0.5,
        status="CLOSED" if pnl is not None else "OPEN",
        strategy_type=strategy,
        legs_json=json.dumps([{"leg": number} for number in range(leg_count)]),
    )


def write_sample_dashboard_transactions_csv(path):
    fieldnames = [
        "Date", "Type", "Sub Type", "Action", "Symbol", "Instrument Type", "Description", "Value",
        "Quantity", "Average Price", "Commissions", "Fees", "Multiplier", "Root Symbol",
        "Underlying Symbol", "Expiration Date", "Strike Price", "Call or Put", "Order #", "Total", "Currency",
    ]

    def row(timestamp, subtype, action, strike, value, order_id, commissions, fees, total):
        return {
            "Date": timestamp,
            "Type": "Trade",
            "Sub Type": subtype,
            "Action": action,
            "Symbol": f"SPXW  260610P{int(strike * 1000):08d}",
            "Instrument Type": "Equity Option",
            "Description": "test transaction",
            "Value": value,
            "Quantity": 1,
            "Average Price": value,
            "Commissions": commissions,
            "Fees": fees,
            "Multiplier": 100,
            "Root Symbol": "SPXW",
            "Underlying Symbol": "SPX",
            "Expiration Date": "6/10/26",
            "Strike Price": strike,
            "Call or Put": "PUT",
            "Order #": order_id,
            "Total": total,
            "Currency": "USD",
        }

    rows = [
        row("2026-06-10T14:00:00+0100", "Sell to Open", "SELL_TO_OPEN", 500, 150, "OPEN-1", -1, -0.5, 148.5),
        row("2026-06-10T14:00:00+0100", "Buy to Open", "BUY_TO_OPEN", 495, -50, "OPEN-1", -1, -0.5, -51.5),
        row("2026-06-10T15:00:00+0100", "Buy to Close", "BUY_TO_CLOSE", 500, -70, "CLOSE-1", 0, -0.5, -70.5),
        row("2026-06-10T15:00:00+0100", "Sell to Close", "SELL_TO_CLOSE", 495, 20, "CLOSE-1", 0, -0.5, 19.5),
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_sample_cash_settlement_csv(path):
    write_sample_dashboard_transactions_csv(path)
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        rows = list(reader)[:2]
    for row in rows:
        row["Date"] = "2026-06-17T15:25:04+0100"
        row["Expiration Date"] = "6/17/26"
        row["Order #"] = "OPEN-CASH"
    rows[0].update({"Strike Price": "500", "Value": "1112", "Commissions": "-1", "Fees": "-0.72", "Total": "1110.28"})
    rows[1].update({"Strike Price": "495", "Value": "-992", "Commissions": "-1", "Fees": "-0.72", "Total": "-993.72"})
    assignment = dict(rows[0])
    assignment.update(
        {
            "Date": "2026-06-17T22:00:00+0100",
            "Type": "Receive Deliver",
            "Sub Type": "Cash Settled Assignment",
            "Action": "",
            "Value": "-800",
            "Commissions": "--",
            "Fees": "-5",
            "Order #": "",
            "Total": "-805",
        }
    )
    exercise = dict(rows[1])
    exercise.update(
        {
            "Date": "2026-06-17T22:00:00+0100",
            "Type": "Receive Deliver",
            "Sub Type": "Cash Settled Exercise",
            "Action": "",
            "Value": "300",
            "Commissions": "--",
            "Fees": "-5",
            "Order #": "",
            "Total": "295",
        }
    )
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows([*rows, assignment, exercise])


def sample_dashboard_api_record(
    timestamp,
    action,
    strike,
    price,
    value,
    net_value,
    order_id,
    *,
    subtype=None,
    underlying="SPX",
    option_code="P",
    expiration_code="260610",
):
    root = f"{underlying}W"
    return {
        "raw": {
            "executed-at": timestamp,
            "transaction-type": "Trade",
            "transaction-sub-type": subtype or action,
            "action": action,
            "symbol": f"{root}  {expiration_code}{option_code}{int(strike * 1000):08d}",
            "underlying-symbol": underlying,
            "quantity": "1",
            "price": str(price),
            "value": str(value),
            "net-value": str(net_value),
            "commission": "-1" if action.endswith("Open") else "0",
            "regulatory-fees": "0",
            "clearing-fees": "-0.5",
            "proprietary-index-option-fees": "0",
            "order-id": str(order_id) if order_id is not None else None,
        }
    }


def sample_dashboard_api_records():
    return [
        sample_dashboard_api_record("2026-06-10T13:00:00+00:00", "Sell to Open", 500, 1.5, 150, 148.5, "OPEN-API"),
        sample_dashboard_api_record("2026-06-10T13:00:00+00:00", "Buy to Open", 495, 0.5, -50, -51.5, "OPEN-API"),
        sample_dashboard_api_record("2026-06-10T14:00:00+00:00", "Buy to Close", 500, 0.7, -70, -70.5, "CLOSE-API"),
        sample_dashboard_api_record("2026-06-10T14:00:00+00:00", "Sell to Close", 495, 0.2, 20, 19.5, "CLOSE-API"),
    ]


def sample_dashboard_api_cash_settlement_records():
    common = {"underlying": "RUT", "option_code": "C", "expiration_code": "260622"}
    records = [
        sample_dashboard_api_record("2026-06-22T14:43:59+00:00", "Sell to Open", 3000, 4.55, 455, 453.7, "OPEN-RUT", **common),
        sample_dashboard_api_record("2026-06-22T14:43:59+00:00", "Buy to Open", 3005, 3.0, -300, -301.3, "OPEN-RUT", **common),
        sample_dashboard_api_record(
            "2026-06-22T20:00:00+00:00",
            "Sell to Close",
            3005,
            0,
            0,
            0,
            None,
            subtype="Expiration",
            **common,
        ),
        sample_dashboard_api_record(
            "2026-06-22T21:00:00+00:00",
            "",
            3000,
            3000,
            -440,
            -445,
            None,
            subtype="Cash Settled Assignment",
            **common,
        ),
    ]
    records[-1]["raw"]["clearing-fees"] = "-5"
    return records


def sample_dashboard_api_butterfly_expiration_records():
    common = {"underlying": "RUT", "option_code": "C", "expiration_code": "260720"}
    records = [
        sample_dashboard_api_record("2026-07-20T14:45:11+00:00", "Sell to Open", 2950, 9.07, 907, 905.7, "OPEN-RUT", **common),
        sample_dashboard_api_record("2026-07-20T14:45:11+00:00", "Buy to Open", 2955, 6.37, -637, -638.3, "OPEN-RUT", **common),
        sample_dashboard_api_record("2026-07-20T18:13:53+00:00", "Buy to Open", 2945, 16.10, -1610, -1611.3, "ADJUST-RUT", **common),
        sample_dashboard_api_record("2026-07-20T18:13:53+00:00", "Sell to Open", 2950, 11.40, 1140, 1138.7, "ADJUST-RUT", **common),
    ]
    for strike, quantity in ((2945, 1), (2950, 2), (2955, 1)):
        record = sample_dashboard_api_record(
            "2026-07-20T20:00:00+00:00", "Sell to Close", strike, 0, 0, 0, None,
            subtype="Expiration", **common,
        )
        record["raw"]["quantity"] = str(quantity)
        records.append(record)
    return records


def test_spx_zero_dte_calendar_groups_daily_and_weekly_realised_pnl():
    trades = [
        sample_spx_0dte_trade("T1", "2026-06-01T14:31:00+00:00", 120.0),
        sample_spx_0dte_trade("T2", "2026-06-01T15:20:00+00:00", -50.0),
        sample_spx_0dte_trade("T3", "2026-06-05", 30.0, dte=None),
        sample_spx_0dte_trade("SPXW", "2026-06-05", 20.0, symbol="SPXW"),
        sample_spx_0dte_trade("RUT", "2026-06-01", 70.0, symbol="RUT"),
        sample_spx_0dte_trade("UNKNOWN", "2026-06-01", None),
        sample_spx_0dte_trade("SPY", "2026-06-01", 999.0, symbol="SPY"),
        sample_spx_0dte_trade("NOT0", "2026-06-02", 999.0, dte=1, expiration="2026-06-03"),
        sample_spx_0dte_trade("IRON-FLY", "2026-06-01", 888.0, strategy="iron-condor", leg_count=4),
        sample_spx_0dte_trade("MISLABELLED-COMPLEX", "2026-06-01", 777.0, strategy="put-credit-spread", leg_count=4),
        sample_spx_0dte_trade("MISSING-LEGS", "2026-06-01", 666.0, strategy="call-credit-spread", leg_count=0),
    ]

    dashboard = build_zero_dte_calendar(trades, date(2026, 6, 1), "SPX")

    june_1 = dashboard.days[date(2026, 6, 1)]
    assert june_1.trade_count == 3
    assert june_1.realised_pnl == 70.0
    assert june_1.unknown_pnl_count == 1
    assert zero_dte_week_total(dashboard.weeks[0]) == 120.0
    assert dashboard.realised_pnl == 120.0
    assert dashboard.trade_count == 5
    assert dashboard.known_trade_count == 4
    assert dashboard.unknown_pnl_count == 1

    index_dashboard = build_zero_dte_calendar(trades, date(2026, 6, 1), "INDEX")
    assert index_dashboard.symbol == "INDEX"
    assert index_dashboard.days[date(2026, 6, 1)].trade_count == 4
    assert index_dashboard.days[date(2026, 6, 1)].realised_pnl == 140.0
    assert index_dashboard.realised_pnl == 190.0


def test_zero_dte_performance_calculates_edge_risk_and_sequence_metrics():
    trades = [
        replace(sample_spx_0dte_trade("UNKNOWN", "2026-06-13T14:00:00+00:00", None), max_risk=400.0),
        replace(sample_spx_0dte_trade("LOSS-2", "2026-06-11T14:00:00+00:00", -150.0), max_risk=400.0),
        replace(sample_spx_0dte_trade("WIN-1", "2026-06-09T14:00:00+00:00", 100.0), max_risk=400.0),
        replace(sample_spx_0dte_trade("NO-RISK-WIN", "2026-06-14T14:00:00+00:00", 50.0), max_risk=None),
        replace(sample_spx_0dte_trade("SCRATCH", "2026-06-12T14:00:00+00:00", 0.0), max_risk=100.0),
        replace(sample_spx_0dte_trade("LOSS-1", "2026-06-10T14:00:00+00:00", -50.0), max_risk=200.0),
    ]

    result = checklist_module.zero_dte_performance(trades)

    assert result.total_trades == 6
    assert result.known_trade_count == 5
    assert result.start_date == date(2026, 6, 9)
    assert result.end_date == date(2026, 6, 14)
    assert result.net_pnl == -50.0
    assert result.win_rate == pytest.approx(0.4)
    assert result.average_pnl == pytest.approx(-10.0)
    assert result.average_winner == pytest.approx(75.0)
    assert result.average_loser == pytest.approx(-100.0)
    assert result.profit_factor == pytest.approx(0.75)
    assert result.return_on_risk == pytest.approx(-100.0 / 1100.0)
    assert result.max_drawdown == 200.0
    assert result.max_losing_streak == 2


def test_zero_dte_performance_handles_profit_factor_and_empty_edge_cases():
    all_wins = checklist_module.zero_dte_performance(
        [
            sample_spx_0dte_trade("W1", "2026-06-01T14:00:00+00:00", 50.0),
            sample_spx_0dte_trade("W2", "2026-06-01T15:00:00+00:00", 75.0),
        ]
    )
    all_losses = checklist_module.zero_dte_performance(
        [sample_spx_0dte_trade("L1", "2026-06-01T14:00:00+00:00", -50.0)]
    )
    scratch_only = checklist_module.zero_dte_performance(
        [sample_spx_0dte_trade("S1", "2026-06-01T14:00:00+00:00", 0.0)]
    )
    unknown_only = checklist_module.zero_dte_performance(
        [sample_spx_0dte_trade("U1", "2026-06-01T14:00:00+00:00", None)]
    )

    assert math.isinf(all_wins.profit_factor)
    assert checklist_module.zero_dte_performance_display(all_wins)["metrics"]["profit_factor"]["text"] == "∞"
    assert all_losses.profit_factor == 0.0
    assert scratch_only.profit_factor is None
    assert scratch_only.max_drawdown == 0.0
    assert scratch_only.max_losing_streak == 0
    assert unknown_only.net_pnl is None
    assert unknown_only.max_drawdown is None
    assert unknown_only.max_losing_streak is None


def test_zero_dte_performance_periods_and_filters_use_only_qualifying_trades():
    trades = [
        sample_spx_0dte_trade("JUNE-SPX", "2026-06-08T14:00:00+00:00", 100.0),
        sample_spx_0dte_trade("JUNE-RUT", "2026-06-09T14:00:00+00:00", -50.0, symbol="RUT"),
        sample_spx_0dte_trade("JULY-SPX", "2026-07-02T14:00:00+00:00", 25.0),
        sample_spx_0dte_trade("SPY", "2026-06-08T14:00:00+00:00", 999.0, symbol="SPY"),
        sample_spx_0dte_trade(
            "COMPLEX",
            "2026-06-08T14:00:00+00:00",
            888.0,
            strategy="iron-condor",
            leg_count=4,
        ),
    ]

    qualifying = checklist_module.zero_dte_dashboard_trades(trades, "INDEX")
    summaries = checklist_module.zero_dte_performance_by_filter(qualifying, date(2026, 6, 1))

    assert {trade.trade_id for trade in qualifying} == {"JUNE-SPX", "JUNE-RUT", "JULY-SPX"}
    assert summaries["ALL"]["month"].net_pnl == 50.0
    assert summaries["ALL"]["all"].net_pnl == 75.0
    assert summaries["SPX"]["month"].net_pnl == 100.0
    assert summaries["SPX"]["all"].known_trade_count == 2
    assert summaries["RUT"]["month"].net_pnl == -50.0
    assert summaries["RUT"]["all"].start_date == date(2026, 6, 9)


def test_zero_dte_deep_analysis_covers_trade_day_month_and_breakdown_metrics():
    trades = [
        sample_spx_0dte_trade("SPX-WIN", "2026-06-01T14:00:00+00:00", 100.0),
        sample_spx_0dte_trade(
            "RUT-LOSS", "2026-06-01T15:00:00+00:00", -50.0, symbol="RUT", strategy="call-credit-spread"
        ),
        sample_spx_0dte_trade("SPX-SCRATCH", "2026-06-02T14:00:00+00:00", 0.0),
        sample_spx_0dte_trade("SPX-WIN-2", "2026-07-01T14:00:00+00:00", 200.0),
        sample_spx_0dte_trade("UNKNOWN", "2026-07-02T14:00:00+00:00", None),
    ]

    analysis = checklist_module.zero_dte_deep_analysis(trades)

    assert analysis["coverage"] == "4/5 known"
    assert analysis["metrics"]["net_pnl"] == 250.0
    assert analysis["metrics"]["record"] == "2W / 1L / 1BE"
    assert analysis["metrics"]["payoff_ratio"] == pytest.approx(3.0)
    assert analysis["metrics"]["median_pnl"] == 50.0
    assert analysis["metrics"]["max_drawdown"] == 50.0
    assert analysis["metrics"]["recovery_factor"] == pytest.approx(5.0)
    assert analysis["metrics"]["average_trade_return"] == pytest.approx(0.15625)
    assert analysis["daily"]["active_days"] == 3
    assert analysis["daily"]["profitable_day_rate"] == pytest.approx(2 / 3)
    assert [month["month"] for month in analysis["monthly"]] == ["2026-06", "2026-07"]
    assert analysis["monthly"][0]["net_pnl"] == 50.0
    assert {row["label"] for row in analysis["breakdowns"]["index"]} == {"SPX", "RUT"}
    assert len(analysis["equity_curve"]) == 4
    assert analysis["equity_curve"][-1]["equity"] == 250.0


def test_spx_zero_dte_dashboard_command_writes_html_from_journal(tmp_path, monkeypatch):
    db_path = tmp_path / "journal.sqlite3"
    output = tmp_path / "dashboard.html"
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    journal_db.upsert_trade(sample_spx_0dte_trade("VISIBLE-TRADE-ID", "2026-06-08", 75.0, account="acct"), db_path)
    journal_db.upsert_trade(sample_spx_0dte_trade("RUT-TRADE-ID", "2026-06-08", 70.0, symbol="RUT", account="acct"), db_path)
    journal_db.upsert_trade(sample_spx_0dte_trade("JULY-TRADE-ID", "2026-07-02", 25.0, account="acct"), db_path)
    journal_db.upsert_trade(sample_spx_0dte_trade("OTHER-ACCOUNT-ID", "2026-06-09", -25.0, account="other"), db_path)
    journal_db.upsert_trade(sample_spx_0dte_trade("UNKNOWN-PNL-ID", "2026-06-10", None, account="acct"), db_path)
    journal_db.upsert_trade(
        sample_spx_0dte_trade("IRON-FLY-ID", "2026-06-10", 800.0, account="acct", strategy="iron-condor", leg_count=4),
        db_path,
    )

    written = write_zero_dte_dashboard(
        SimpleNamespace(month="2026-06", symbol="INDEX", account="acct", output=str(output))
    )

    html = written.read_text(encoding="utf-8")
    assert written == output
    assert "Anti-Vestor Premium Popper Trades" in html
    assert '<meta http-equiv="refresh" content="30">' in html
    assert 'data-dashboard-filter="ALL"' in html
    assert 'data-dashboard-filter="SPX"' in html
    assert 'data-dashboard-filter="RUT"' in html
    assert 'data-sync-journal' in html
    assert 'fetch("/api/sync-journal"' in html
    assert 'fetch("/api/sync-journal/status"' in html
    assert 'data-symbol="SPX" data-pnl="75.00" data-known="true"' in html
    assert 'data-symbol="RUT" data-pnl="70.00" data-known="true"' in html
    assert "applySymbolFilter" in html
    assert "Trade performance" in html
    assert "Average winner / loser" in html
    assert "Maximum drawdown" in html
    assert 'data-performance-period="month"' in html
    assert '"range":"8 Jun–2 Jul 2026"' in html
    assert "updatePerformance(selected)" in html
    assert 'data-dashboard-tab="analysis"' in html
    assert "All-time trade analysis" in html
    assert "Trading-day consistency" in html
    assert "Cumulative realised P/L" in html
    assert "Monthly performance" in html
    assert 'id="analysis-data"' in html
    assert "updateAnalysis(selected)" in html
    assert "+$75 - SPX" in html
    assert "+$70 - RUT" in html
    assert "UNKNOWN - SPX" in html
    assert "1 unresolved" in html
    assert "VISIBLE-TRADE-ID" not in html
    assert "RUT-TRADE-ID" not in html
    assert "UNKNOWN-PNL-ID" not in html
    assert "+$800" not in html
    assert "put-credit-spread" not in html
    assert "500/495P" not in html
    assert "-$25" not in html


def test_zero_dte_dashboard_adds_matched_transaction_details_tab(tmp_path, monkeypatch):
    db_path = tmp_path / "journal.sqlite3"
    output = tmp_path / "dashboard.html"
    transactions_csv = tmp_path / "transactions.csv"
    cache = tmp_path / "transactions.json"
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    journal_db.upsert_trade(sample_spx_0dte_trade("MATCHED", "2026-06-10", 50.0), db_path)
    write_sample_dashboard_transactions_csv(transactions_csv)

    written = write_zero_dte_dashboard(
        SimpleNamespace(
            month="2026-06",
            symbol="INDEX",
            account=None,
            output=str(output),
            transactions_csv=str(transactions_csv),
            transactions_start=date(2026, 6, 9),
            transactions_cache=str(cache),
        )
    )

    html = written.read_text(encoding="utf-8")
    start, cached = load_dashboard_trade_detail_cache(cache)
    assert start == date(2026, 6, 9)
    assert len(cached) == 1
    assert cached[0].entry_credit == 100.0
    assert cached[0].exit_cost == 50.0
    assert cached[0].gross_pnl == 50.0
    assert cached[0].transaction_costs == 4.0
    assert cached[0].net_pnl == 46.0
    assert cached[0].dashboard_basis_pnl == 50.0
    assert cached[0].dashboard_basis == "GROSS_FILLS"
    assert cached[0].dashboard_pnl == 50.0
    assert cached[0].match_status == "MATCH"
    assert 'data-dashboard-tab="transactions"' in html
    assert "Sell to open" in html
    assert "Buy to close" in html
    assert "Entered 14:00:00 +01:00" in html
    assert "Exited 15:00:00 +01:00" in html
    assert "OPEN-1" in html
    assert "CLOSE-1" in html
    assert "MATCH" in html
    card_id = checklist_module.dashboard_trade_card_id(cached[0])
    assert f'data-open-trade-card="{card_id}"' in html
    assert f'data-trade-card-id="{card_id}"' in html
    assert "Credit collected" in html
    assert "Cost to close" in html
    assert "Trade result" in html
    assert "Trade notes" in html
    assert "refreshTradeNote" in html
    assert "Attach screenshot" in html
    assert "refreshScreenshot" in html
    assert 'data-calendar-month>June 2026' in html
    assert 'href="?month=2026-05"' in html
    assert 'href="?month=2026-07"' in html

    screenshot_dir = tmp_path / "screenshots"
    screenshot_dir.mkdir()
    (screenshot_dir / f"{card_id}.png").write_bytes(b"\x89PNG\r\n\x1a\nexample")
    args = SimpleNamespace(
        month="2026-06",
        symbol="INDEX",
        account=None,
        output=str(output),
        transactions_csv=None,
        transactions_start=date(2026, 6, 9),
        transactions_cache=str(cache),
        screenshot_dir=str(screenshot_dir),
    )
    write_zero_dte_dashboard(args)
    regenerated = output.read_text(encoding="utf-8")
    assert f"screenshots/{card_id}.png" in regenerated


def test_dashboard_transaction_details_tally_cash_settlement_on_broker_net_basis(tmp_path):
    transactions_csv = tmp_path / "cash-settlement.csv"
    write_sample_cash_settlement_csv(transactions_csv)
    trade = sample_spx_0dte_trade("CASH", "2026-06-17", -380.0)

    details = dashboard_trade_details_from_csv(transactions_csv, [trade], date(2026, 6, 9))

    assert len(details) == 1
    detail = details[0]
    assert detail.entry_credit == 120.0
    assert detail.exit_cost == 500.0
    assert detail.gross_pnl == -380.0
    assert detail.transaction_costs == 13.44
    assert detail.net_pnl == -393.44
    assert detail.dashboard_basis_pnl == -380.0
    assert detail.dashboard_basis == "GROSS_FILLS"
    assert detail.dashboard_pnl == -380.0
    assert detail.match_status == "MATCH"
    assert detail.exit_source == "CASH_SETTLEMENT"


def test_dashboard_transaction_csv_treats_expiration_subtype_as_settlement(tmp_path):
    transactions_csv = tmp_path / "expiration.csv"
    write_sample_dashboard_transactions_csv(transactions_csv)
    with transactions_csv.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        rows = list(reader)
    expiration_rows = []
    for row in rows[:2]:
        settlement = dict(row)
        settlement.update(
            {
                "Date": "2026-06-10T20:00:00+0100",
                "Type": "Receive Deliver",
                "Sub Type": "Expiration",
                "Action": "BUY_TO_CLOSE" if row["Action"] == "SELL_TO_OPEN" else "SELL_TO_CLOSE",
                "Value": "0",
                "Total": "0",
                "Commissions": "--",
                "Fees": "0",
                "Order #": "",
            }
        )
        expiration_rows.append(settlement)
    with transactions_csv.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows([*rows[:2], *expiration_rows])

    details = dashboard_trade_details_from_csv(
        transactions_csv,
        [sample_spx_0dte_trade("EXPIRED", "2026-06-10", 100.0)],
        date(2026, 6, 9),
    )

    assert len(details) == 1
    assert details[0].exit_source == "EXPIRATION"
    assert details[0].gross_pnl == 100.0
    assert details[0].match_status == "MATCH"


def test_dashboard_transaction_details_build_from_api_history_records():
    trade = sample_spx_0dte_trade("API-MATCH", "2026-06-10", 50.0)

    details = dashboard_trade_details_from_api_records(
        sample_dashboard_api_records(),
        [trade],
        date(2026, 6, 9),
    )

    assert len(details) == 1
    detail = details[0]
    assert detail.opened_at == "2026-06-10T14:00:00+01:00"
    assert detail.closed_at == "2026-06-10T15:00:00+01:00"
    assert detail.entry_order_id == "OPEN-API"
    assert detail.exit_order_id == "CLOSE-API"
    assert detail.entry_credit == 100.0
    assert detail.exit_cost == 50.0
    assert detail.gross_pnl == 50.0
    assert detail.net_pnl == 46.0
    assert detail.match_status == "MATCH"


def test_dashboard_transaction_details_keep_api_opening_without_exit_as_unresolved():
    trade = sample_spx_0dte_trade("API-OPEN", "2026-06-10", None)

    details = dashboard_trade_details_from_api_records(
        sample_dashboard_api_records()[:2],
        [trade],
        date(2026, 6, 9),
    )

    assert len(details) == 1
    assert details[0].closed_at is None
    assert details[0].exit_legs == ()
    assert details[0].exit_source == "UNRESOLVED"
    assert details[0].match_status == "UNRESOLVED"


def test_dashboard_transaction_details_match_api_cash_assignment_with_expired_long_leg():
    trade = replace(
        sample_spx_0dte_trade(
            "RUT-CASH",
            "2026-06-22",
            -285.0,
            symbol="RUT",
            strategy="call-credit-spread",
        ),
        strikes="3000/3005C",
    )

    details = dashboard_trade_details_from_api_records(
        sample_dashboard_api_cash_settlement_records(),
        [trade],
        date(2026, 6, 9),
    )

    assert len(details) == 1
    detail = details[0]
    assert detail.exit_source == "CASH_SETTLEMENT"
    assert {leg.action for leg in detail.exit_legs} == {"CASH_SETTLED_ASSIGNMENT", "EXPIRATION"}
    assert next(leg for leg in detail.exit_legs if leg.action == "EXPIRATION").price == 0.0
    assert detail.entry_credit == 155.0
    assert detail.exit_cost == 440.0
    assert detail.gross_pnl == -285.0
    assert detail.dashboard_basis_pnl == -285.0
    assert detail.dashboard_pnl == -285.0
    assert detail.match_status == "MATCH"


def test_dashboard_transaction_details_resolve_butterfly_adjusted_spread_at_expiration(tmp_path):
    trade = replace(
        sample_spx_0dte_trade(
            "RUT-BUTTERFLY",
            "2026-07-20",
            -200.0,
            symbol="RUT",
            strategy="call-credit-spread",
        ),
        strikes="2950/2955C",
    )

    details = dashboard_trade_details_from_api_records(
        sample_dashboard_api_butterfly_expiration_records(),
        [trade],
        date(2026, 7, 20),
    )

    assert len(details) == 1
    detail = details[0]
    assert detail.exit_source == "EXPIRATION"
    assert len(detail.adjustment_legs) == 2
    assert {(leg.strike, leg.quantity) for leg in detail.exit_legs} == {(2945.0, 1), (2950.0, 2), (2955.0, 1)}
    assert detail.gross_pnl == -200.0
    assert detail.net_pnl == -205.2
    assert detail.dashboard_basis_pnl == -200.0
    assert detail.dashboard_pnl == -200.0
    assert detail.match_status == "MATCH"

    cache = tmp_path / "butterfly-details.json"
    write_dashboard_trade_detail_cache(cache, details, date(2026, 7, 20))
    _, cached = load_dashboard_trade_detail_cache(cache)
    assert len(cached[0].adjustment_legs) == 2


def test_dashboard_api_refresh_preserves_larger_existing_cache(monkeypatch, tmp_path):
    cache = tmp_path / "details.json"
    start = date(2026, 6, 9)
    trade = sample_spx_0dte_trade("API-MATCH", "2026-06-10", 50.0)
    existing = dashboard_trade_details_from_api_records(sample_dashboard_api_records(), [trade], start)
    checklist_module.write_dashboard_trade_detail_cache(cache, existing, start)

    async def empty_history(session, account, start_date, end_date, limit):
        return []

    monkeypatch.setattr(checklist_module, "fetch_account_history", empty_history)
    with pytest.raises(ValueError, match="fewer than the existing"):
        asyncio.run(
            checklist_module.refresh_dashboard_transaction_cache_from_api(
                object(),
                object(),
                cache,
                start,
                date(2026, 7, 1),
                [trade],
            )
        )

    cached_start, cached = load_dashboard_trade_detail_cache(cache)
    assert cached_start == start
    assert len(cached) == 1
    assert cached[0].match_status == "MATCH"


def test_sync_journal_updates_persistent_index_zero_dte_dashboard(monkeypatch, tmp_path, capsys):
    db_path = tmp_path / "journal.sqlite3"
    output = tmp_path / "index-0dte-dashboard.html"
    trade_date = date.today().replace(day=1).isoformat()
    journal_db.upsert_trade(sample_spx_0dte_trade("SPX-TRADE-ID", trade_date, -115.0, symbol="SPX"), db_path)
    journal_db.upsert_trade(sample_spx_0dte_trade("RUT-TRADE-ID", trade_date, 70.0, symbol="RUT"), db_path)
    journal_db.upsert_trade(sample_spx_0dte_trade("SPY-TRADE-ID", trade_date, 999.0, symbol="SPY"), db_path)
    journal_db.upsert_trade(
        sample_spx_0dte_trade("IRON-FLY-ID", trade_date, 888.0, strategy="iron-condor", leg_count=4),
        db_path,
    )
    install_sync_journal_fakes(monkeypatch, [], db_path, [])

    asyncio.run(
        sync_journal(
            SimpleNamespace(
                account=None,
                quote_timeout=0,
                debug=False,
                debug_fills=False,
                debug_adjustments=False,
                index_0dte_backfill_days=0,
                dashboard_output=str(output),
                no_dashboard=False,
            )
        )
    )

    html = output.read_text(encoding="utf-8")
    assert "+$70 - RUT" in html
    assert "-$115 - SPX" in html
    assert "+$999" not in html
    assert "+$888" not in html
    assert "SPY-TRADE-ID" not in html
    assert "0DTE dashboard updated" in capsys.readouterr().out


def test_sync_journal_refreshes_dashboard_transaction_cache_from_api(monkeypatch, tmp_path, capsys):
    db_path = tmp_path / "journal.sqlite3"
    output = tmp_path / "index-0dte-dashboard.html"
    cache = tmp_path / "index-0dte-transactions.json"
    calls = []
    install_sync_journal_fakes(monkeypatch, [], db_path, [])

    async def fake_refresh(session, account, cache_path, start_date, end_date, journal_trades):
        calls.append((cache_path, start_date, end_date, journal_trades))
        return 18

    monkeypatch.setattr(checklist_module, "refresh_dashboard_transaction_cache_from_api", fake_refresh)
    asyncio.run(
        sync_journal(
            SimpleNamespace(
                account=None,
                quote_timeout=0,
                debug=False,
                debug_fills=False,
                debug_adjustments=False,
                index_0dte_backfill_days=0,
                dashboard_output=str(output),
                dashboard_transactions_cache=str(cache),
                dashboard_transactions_start=date(2026, 6, 9),
                no_dashboard_transactions_api=False,
                no_dashboard=False,
            )
        )
    )

    assert len(calls) == 1
    assert calls[0][0] == cache
    assert calls[0][1] == date(2026, 6, 9)
    assert calls[0][2] == date.today()
    output_text = capsys.readouterr().out
    assert "Dashboard transaction details refreshed 18 from API" in output_text
    assert "0DTE dashboard updated" in output_text


def test_zero_dte_dashboard_parser_defaults_to_index_view():
    args = build_parser().parse_args(["spx-0dte-dashboard"])

    assert args.symbol == "INDEX"
    assert args.transactions_cache == "index-0dte-transactions.json"
    assert args.screenshot_dir == "index-0dte-trade-images"
    assert args.serve is False
    assert args.port == 8765


def test_quick_dashboard_parser_syncs_and_serves_with_one_command():
    args = build_parser().parse_args(["dashboard"])

    assert args.dashboard_output == "index-0dte-dashboard.html"
    assert args.dashboard_transactions_cache == "index-0dte-transactions.json"
    assert args.output == "index-0dte-dashboard.html"
    assert args.screenshot_dir == "index-0dte-trade-images"
    assert args.index_0dte_backfill_days == 7
    assert args.serve is True
    assert args.open is True
    assert args.initial_sync is True
    assert args.dashboard_sync_enabled is True
    assert args.port == 8765
    assert args.host == "tailscale"


def test_quick_dashboard_parser_supports_quiet_persistent_service():
    args = build_parser().parse_args(["dashboard", "--no-open", "--no-initial-sync"])

    assert args.open is False
    assert args.initial_sync is False
    assert args.serve is True
    assert args.dashboard_sync_enabled is True


def test_dashboard_host_uses_tailscale_ipv4(monkeypatch):
    monkeypatch.setattr(checklist_module.shutil, "which", lambda command: "/usr/local/bin/tailscale")
    monkeypatch.setattr(
        checklist_module.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(stdout="100.99.188.80\n"),
    )

    assert checklist_module.resolve_dashboard_host("tailscale") == (
        "100.99.188.80",
        "Network scope: Tailnet devices only.",
    )


def test_dashboard_host_falls_back_to_localhost_without_tailscale(monkeypatch):
    monkeypatch.setattr(checklist_module.shutil, "which", lambda command: None)

    assert checklist_module.resolve_dashboard_host("tailscale") == (
        "127.0.0.1",
        "Tailscale address unavailable; using localhost only.",
    )


def test_quick_dashboard_dispatch_syncs_before_opening(monkeypatch):
    events = []

    async def fake_sync(args):
        events.append(("sync", args.command))

    def fake_show(args):
        events.append(("show", args.command))

    monkeypatch.setattr(checklist_module, "sync_journal", fake_sync)
    monkeypatch.setattr(checklist_module, "show_zero_dte_dashboard", fake_show)

    args = build_parser().parse_args(["dashboard", "--month", "2026-06", "--port", "8766"])
    asyncio.run(checklist_module.dispatch_command(args))

    assert events == [("sync", "dashboard"), ("show", "dashboard")]
    assert args.month == "2026-06"
    assert args.port == 8766


def test_quick_dashboard_dispatch_can_start_without_initial_sync(monkeypatch):
    events = []

    async def fake_sync(args):
        events.append(("sync", args.command))

    def fake_show(args):
        events.append(("show", args.command))

    monkeypatch.setattr(checklist_module, "sync_journal", fake_sync)
    monkeypatch.setattr(checklist_module, "show_zero_dte_dashboard", fake_show)

    args = build_parser().parse_args(["dashboard", "--no-initial-sync"])
    asyncio.run(checklist_module.dispatch_command(args))

    assert events == [("show", "dashboard")]


def test_zero_dte_dashboard_reports_port_conflict_without_opening_browser(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "journal.sqlite3"
    output = tmp_path / "dashboard.html"
    opened_urls = []
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    monkeypatch.setattr(
        checklist_module,
        "create_dashboard_server",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError(errno.EADDRINUSE, "Address already in use")),
    )
    monkeypatch.setattr(checklist_module.webbrowser, "open", opened_urls.append)

    checklist_module.show_zero_dte_dashboard(
        SimpleNamespace(
            month="2026-06",
            symbol="INDEX",
            account=None,
            output=str(output),
            transactions_csv=None,
            transactions_start=None,
            transactions_cache=None,
            screenshot_dir=str(tmp_path / "screenshots"),
            serve=True,
            port=8765,
            open=True,
        )
    )

    assert opened_urls == []
    terminal_output = capsys.readouterr().out
    assert "Port 8765 is already in use" in terminal_output
    assert "--port 8766" in terminal_output


def test_zero_dte_dashboard_parser_accepts_transaction_export_options():
    args = build_parser().parse_args(
        [
            "spx-0dte-dashboard",
            "--transactions-csv",
            "history.csv",
            "--transactions-start",
            "2026-06-09",
            "--transactions-cache",
            "details.json",
        ]
    )

    assert args.transactions_csv == "history.csv"
    assert args.transactions_start == date(2026, 6, 9)
    assert args.transactions_cache == "details.json"


def test_sync_journal_parser_updates_dashboard_by_default():
    args = build_parser().parse_args(["sync-journal"])

    assert args.dashboard_output == "index-0dte-dashboard.html"
    assert args.dashboard_transactions_cache == "index-0dte-transactions.json"
    assert args.dashboard_transactions_start is None
    assert args.dashboard_screenshot_dir == "index-0dte-trade-images"
    assert args.no_dashboard_transactions_api is False
    assert args.no_dashboard is False


def test_spx_zero_dte_add_creates_dashboard_visible_journal_row(tmp_path, monkeypatch):
    db_path = tmp_path / "journal.sqlite3"
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    args = build_parser().parse_args(
        [
            "spx-0dte-add",
            "--date",
            "2026-06-11",
            "--strategy",
            "call-credit-spread",
            "--strikes",
            "6000/6010C",
            "--pnl",
            "125",
            "--entry-credit",
            "1.25",
            "--exit-debit",
            "0.00",
            "--max-risk",
            "875",
            "--account",
            "acct",
        ]
    )

    checklist_module.add_manual_spx_0dte_trade(args)

    rows = journal_db.list_trades({"symbol": "SPX", "limit": 10}, db_path)
    assert len(rows) == 1
    assert rows[0].symbol == "SPX"
    assert rows[0].expiration == "2026-06-11"
    assert rows[0].dte_at_entry == 0
    assert rows[0].realised_pnl == 125.0
    assert rows[0].realised_pnl_source == "MANUAL"
    assert len(json.loads(rows[0].legs_json)) == 2
    dashboard = build_zero_dte_calendar(rows, date(2026, 6, 1), "SPX")
    assert dashboard.days[date(2026, 6, 11)].realised_pnl == 125.0


def test_spx_zero_dte_add_rejects_conflicting_entry_cashflows():
    args = SimpleNamespace(
        date=date(2026, 6, 11),
        strategy="put-credit-spread",
        strikes="5900/5890P",
        pnl=25.0,
        quantity=1,
        entry_credit=1.0,
        entry_debit=0.5,
        exit_credit=None,
        exit_debit=None,
        max_risk=None,
        status=None,
        closed_at=None,
        account=None,
        trade_id=None,
        notes="",
        tags="",
    )

    try:
        checklist_module.build_manual_spx_0dte_trade(args)
    except ValueError as exc:
        assert "--entry-credit" in str(exc)
    else:
        assert False, "expected conflicting cashflow validation to fail"


def test_grouped_trade_persistence(tmp_path):
    strategy = monitor_put_spread()
    trade = journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8))

    journal_db.upsert_trade(trade, tmp_path / "journal.sqlite3")
    rows = journal_db.list_trades({"limit": 10}, tmp_path / "journal.sqlite3")

    assert len(rows) == 1
    assert rows[0].symbol == "SPY"
    assert rows[0].strategy_type == "put-credit-spread"
    assert rows[0].entry_credit == 1.0


def test_duplicate_sync_protection(tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    trade = sample_journal_trade(status="OPEN", pnl=None)

    journal_db.upsert_trade(trade, db_path)
    journal_db.upsert_trade(trade, db_path)

    assert len(journal_db.list_trades({"limit": 10}, db_path)) == 1


def test_expectancy_and_premium_capture_calculations():
    trades = [
        sample_journal_trade("W1", pnl=50.0),
        sample_journal_trade("L1", pnl=-25.0),
    ]
    block = stat_block(trades)

    assert block.expectancy == 12.5
    assert premium_capture(trades[0]) == 0.5


def test_stats_grouping_by_strategy_symbol_and_dte():
    trades = [
        sample_journal_trade("A", symbol="SPY", strategy="put-credit-spread", pnl=50.0),
        sample_journal_trade("B", symbol="IWM", strategy="iron-condor", pnl=-20.0),
    ]

    assert group_stats(trades, "strategy")["put-credit-spread"].trades == 1
    assert group_stats(trades, "symbol")["IWM"].total_realised_pnl == -20.0
    assert group_stats(trades, "dte")["31+"].trades == 2


def test_open_trade_marked_closed_when_missing(tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    trade = sample_journal_trade(status="OPEN", pnl=None)
    journal_db.upsert_trade(trade, db_path)

    changed = journal_db.mark_missing_closed(set(), None, "2026-05-09T00:00:00+00:00", db_path)
    rows = journal_db.list_trades({"limit": 10}, db_path)

    assert changed == 1
    assert rows[0].status == "CLOSED"
    assert rows[0].realised_pnl is None


def test_long_call_closed_with_matching_sell_to_close_fill_calculates_realised_pnl():
    trade = journal_trade_from_strategy(
        group_open_strategies([single_option_leg("call", 1, avg=0.53, mark=0.53)])[0],
        "acct",
        date(2026, 5, 8),
    )
    fill = ClosingFill(
        underlying="F",
        expiration=date(2026, 6, 19),
        option_type="call",
        strike=12,
        action="Sell to Close",
        quantity=1,
        price=0.71,
    )

    close = reconcile_trade_close_from_fills(trade, [fill], "2026-05-14T12:00:00+00:00")

    assert close is not None
    assert close.net_closing_cashflow == 71.0
    assert close.realised_pnl == 18.0
    assert close.exit_credit == 0.71
    assert close.source == "FILL_RECONCILED"


def test_long_call_closed_without_fill_remains_unknown():
    trade = journal_trade_from_strategy(
        group_open_strategies([single_option_leg("call", 1, avg=0.53, mark=0.53)])[0],
        "acct",
        date(2026, 5, 8),
    )

    assert reconcile_trade_close_from_fills(trade, [], "2026-05-14T12:00:00+00:00") is None


def test_credit_spread_closing_fills_calculate_realised_pnl_using_cashflows():
    strategy = group_open_strategies(
        [
            PositionLeg(symbol="SPY  260619P00500000", streamer_symbol=".SPY500P", underlying="SPY", expiration=date(2026, 6, 19), option_type="put", strike=500, quantity=-1, average_open_price=1.20),
            PositionLeg(symbol="SPY  260619P00495000", streamer_symbol=".SPY495P", underlying="SPY", expiration=date(2026, 6, 19), option_type="put", strike=495, quantity=1, average_open_price=0.40),
        ]
    )[0]
    trade = journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8))
    fills = [
        ClosingFill(underlying="SPY", expiration=date(2026, 6, 19), option_type="put", strike=500, action="Buy to Close", quantity=1, price=0.50),
        ClosingFill(underlying="SPY", expiration=date(2026, 6, 19), option_type="put", strike=495, action="Sell to Close", quantity=1, price=0.10),
    ]

    close = reconcile_trade_close_from_fills(trade, fills, "2026-05-14T12:00:00+00:00")

    assert close is not None
    assert trade.net_opening_cashflow == 80.0
    assert close.net_closing_cashflow == -40.0
    assert close.realised_pnl == 40.0
    assert close.exit_debit == 0.40


def test_disappeared_position_is_not_given_fake_pnl_without_close_fill():
    trade = journal_trade_from_strategy(
        group_open_strategies([single_option_leg("call", 1, avg=0.53, mark=0.53)])[0],
        "acct",
        date(2026, 5, 8),
    )
    closed = checklist_module.trade_with_reconciled_close(trade, None, "2026-05-14T12:00:00+00:00")

    assert closed.status == "CLOSED"
    assert closed.realised_pnl is None
    assert closed.realised_pnl_source == "UNKNOWN"
    assert "closing fill not found" in closed.notes


def test_reconciled_close_sets_fill_reconciled_source():
    trade = journal_trade_from_strategy(
        group_open_strategies([single_option_leg("call", 1, avg=0.53, mark=0.53)])[0],
        "acct",
        date(2026, 5, 8),
    )
    fill = ClosingFill("F", date(2026, 6, 19), "call", 12, "Sell to Close", 1, 0.71)
    close = reconcile_trade_close_from_fills(trade, [fill], "2026-05-14T12:00:00+00:00")
    closed = checklist_module.trade_with_reconciled_close(trade, close, "2026-05-14T12:00:00+00:00")

    assert closed.realised_pnl_source == "FILL_RECONCILED"
    assert closed.realised_pnl == 18.0


def test_reconciled_credit_close_persists_effective_premium_capture():
    trade = sample_journal_trade(pnl=50.0)
    close = checklist_module.ReconciledClose("2026-05-08", -50.0, 50.0, None, 0.5, "FILL_RECONCILED")

    closed = checklist_module.trade_with_reconciled_close(trade, close, "2026-05-08")

    assert closed.premium_capture == 0.5


def test_premium_capture_refuses_conflicting_cashflow_or_zero_quantity():
    conflicting = replace(sample_journal_trade(), net_opening_cashflow=0.0, premium_capture=None)
    zero_quantity = replace(sample_journal_trade(), quantity=0, net_opening_cashflow=None, premium_capture=None)

    assert premium_capture(conflicting) is None
    assert premium_capture(zero_quantity) is None


def test_long_butterfly_classification_is_strict_and_metadata_repair_is_idempotent():
    legs = [
        PositionLeg(symbol="X1", underlying="XYZ", expiration=date(2026, 6, 19), option_type="call", strike=100, quantity=1, average_open_price=1.0),
        PositionLeg(symbol="X2", underlying="XYZ", expiration=date(2026, 6, 19), option_type="call", strike=105, quantity=-2, average_open_price=0.5),
        PositionLeg(symbol="X3", underlying="XYZ", expiration=date(2026, 6, 19), option_type="call", strike=110, quantity=1, average_open_price=0.2),
    ]
    butterfly = checklist_module.long_butterfly_strategy(legs)
    assert butterfly and butterfly.strategy == "long-call-butterfly"
    assert butterfly.max_loss == 0.0 or butterfly.max_loss > 0
    uneven = legs[2].model_copy(update={"strike": 111})
    assert checklist_module.long_butterfly_strategy([legs[0], legs[1], uneven]) is None

    original = replace(sample_journal_trade(strategy="unknown-complex"), legs_json=checklist_module.legs_payload(legs), source_account="acct", realised_pnl_source="FILL_RECONCILED")
    repaired = checklist_module.repair_derived_journal_trade(original)
    assert repaired.strategy_type == "long-call-butterfly"
    assert repaired.legs_json == original.legs_json
    assert repaired.source_account == original.source_account
    assert repaired.realised_pnl_source == original.realised_pnl_source
    assert checklist_module.repair_derived_journal_trade(repaired) == repaired


def test_closed_journal_trade_without_realised_pnl_shows_no_close_fill():
    trade = sample_journal_trade(trade_id="UNKNOWN", pnl=None, status="CLOSED")

    assert journal_live_pnl_text(trade, {}) == "UNKNOWN [NO CLOSE FILL]"


def test_manual_journal_set_exit_updates_realised_pnl(tmp_path, monkeypatch):
    db_path = tmp_path / "journal.sqlite3"
    trade = journal_trade_from_strategy(
        group_open_strategies([single_option_leg("call", 1, avg=0.53, mark=0.53)])[0],
        "acct",
        date(2026, 5, 8),
    )
    journal_db.upsert_trade(trade, db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    checklist_module.set_journal_exit(SimpleNamespace(trade_id=trade.trade_id, exit_price=0.71, exit_cashflow=None, closed_at="2026-05-14"))
    row = journal_db.get_trade(trade.trade_id, db_path)

    assert row is not None
    assert row.status == "CLOSED"
    assert row.realised_pnl == 18.0
    assert row.realised_pnl_source == "MANUAL"
    assert journal_exit_text(row) == "exit credit $0.71"


def test_manual_journal_set_exit_repairs_closed_long_call_pnl(tmp_path, monkeypatch):
    db_path = tmp_path / "journal.sqlite3"
    trade = journal_trade_from_strategy(
        group_open_strategies([single_option_leg("call", 1, avg=0.53, mark=0.53)])[0],
        "acct",
        date(2026, 5, 8),
    )
    trade = replace(trade, status="CLOSED", closed_at="2026-05-14", realised_pnl=None, realised_pnl_source="UNKNOWN")
    journal_db.upsert_trade(trade, db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    checklist_module.set_journal_exit(SimpleNamespace(trade_id=trade.trade_id, exit_price=0.71, exit_cashflow=None, closed_at="2026-05-14"))
    row = journal_db.get_trade(trade.trade_id, db_path)

    assert row is not None
    assert row.status == "CLOSED"
    assert row.exit_credit == 0.71
    assert row.realised_pnl == 18.0
    assert row.realised_pnl_source == "MANUAL"


def test_unknown_pricing_persists_without_inventing_values(tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    exp = date(2026, 6, 19)
    legs = [
        PositionLeg(symbol="SPY  260619P00500000", streamer_symbol=".SPY500P", underlying="SPY", expiration=exp, option_type="put", strike=500, quantity=-1),
        PositionLeg(symbol="SPY  260619P00495000", streamer_symbol=".SPY495P", underlying="SPY", expiration=exp, option_type="put", strike=495, quantity=1),
    ]
    trade = journal_trade_from_strategy(group_open_strategies(legs)[0], "acct", date(2026, 5, 8))

    journal_db.upsert_trade(trade, db_path)
    row = journal_db.list_trades({"limit": 10}, db_path)[0]

    assert row.entry_credit is None
    assert row.realised_pnl is None
    assert row.tags == "[UNKNOWN-CREDIT]"


def test_open_journal_trade_uses_live_monitor_pnl_display():
    strategy = monitor_put_spread()
    trade = journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8))
    row = journal_live_pnl_for_strategy(trade, strategy, monitor_quotes(), "acct")

    assert journal_live_pnl_text(trade, {trade.trade_id: row}) == "+$60 (+60%) live"


def test_open_journal_trade_without_entry_credit_shows_no_entry_credit():
    exp = date(2026, 6, 19)
    legs = [
        PositionLeg(symbol="SPY  260619P00500000", streamer_symbol=".SPY500P", underlying="SPY", expiration=exp, option_type="put", strike=500, quantity=-1),
        PositionLeg(symbol="SPY  260619P00495000", streamer_symbol=".SPY495P", underlying="SPY", expiration=exp, option_type="put", strike=495, quantity=1),
    ]
    trade = journal_trade_from_strategy(group_open_strategies(legs)[0], "acct", date(2026, 5, 8))

    assert journal_live_pnl_text(trade, {}) == "UNKNOWN [NO ENTRY CREDIT]"


def test_open_journal_trade_without_live_mark_shows_no_live_mark():
    trade = journal_trade_from_strategy(monitor_put_spread(), "acct", date(2026, 5, 8))

    assert journal_live_pnl_text(trade, {}) == "UNKNOWN [NO LIVE MARK]"


def test_closed_journal_trade_uses_realised_pnl_not_live_value():
    trade = sample_journal_trade(trade_id="CLOSED", pnl=42.0, status="CLOSED")
    strategy = monitor_put_spread()
    live = journal_live_pnl_for_strategy(journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8)), strategy, monitor_quotes(), "acct")

    assert journal_live_pnl_text(trade, {"CLOSED": live}) == "+$42"


def test_live_close_debit_short_put_spread_losing_three_dollars():
    exp = date(2026, 6, 19)
    strategy = group_open_strategies(
        [
            PositionLeg(symbol="SPY  260619P00500000", streamer_symbol=".SPY500P", underlying="SPY", expiration=exp, option_type="put", strike=500, quantity=-1, average_open_price=0.20, current_mark=0.25),
            PositionLeg(symbol="SPY  260619P00495000", streamer_symbol=".SPY495P", underlying="SPY", expiration=exp, option_type="put", strike=495, quantity=1, average_open_price=0.0, current_mark=0.02),
        ]
    )[0]
    trade = JournalTrade(
        trade_id="T",
        opened_at="2026-05-08",
        closed_at=None,
        symbol="SPY",
        strategy_type="put-credit-spread",
        expiration="2026-06-19",
        dte_at_entry=42,
        quantity=1,
        strikes="500/495P",
        entry_credit=0.20,
        exit_debit=None,
        max_risk=480,
        realised_pnl=None,
        pnl_pct_of_max=None,
        winner=None,
        status="OPEN",
    )
    quotes = {
        ".SPY500P": QuotePoint(symbol=".SPY500P", bid=0.24, ask=0.25),
        ".SPY495P": QuotePoint(symbol=".SPY495P", bid=0.02, ask=0.03),
    }
    row = journal_live_pnl_for_strategy(trade, strategy, quotes, "acct")

    assert live_close_debit(strategy, quotes) == 0.23
    assert row.pnl == -3.0


def test_short_option_mark_down_gains_twenty_dollars():
    exp = date(2026, 6, 19)
    leg = PositionLeg(
        symbol="SPY  260619P00500000",
        streamer_symbol=".SPY500P",
        underlying="SPY",
        expiration=exp,
        option_type="put",
        strike=500,
        quantity=-1,
        average_open_price=1.00,
        current_mark=0.80,
    )

    assert leg_live_pnl(leg, {}) == 20.0


def test_short_option_mark_up_loses_twenty_dollars():
    exp = date(2026, 6, 19)
    leg = PositionLeg(
        symbol="SPY  260619P00500000",
        streamer_symbol=".SPY500P",
        underlying="SPY",
        expiration=exp,
        option_type="put",
        strike=500,
        quantity=-1,
        average_open_price=1.00,
        current_mark=1.20,
    )

    assert leg_live_pnl(leg, {}) == -20.0


def test_long_option_mark_up_gains_thirty_dollars():
    exp = date(2026, 6, 19)
    leg = PositionLeg(
        symbol="SPY  260619P00495000",
        streamer_symbol=".SPY495P",
        underlying="SPY",
        expiration=exp,
        option_type="put",
        strike=495,
        quantity=1,
        average_open_price=0.50,
        current_mark=0.80,
    )

    assert leg_live_pnl(leg, {}) == 30.0


def test_put_credit_spread_live_pnl_sums_leg_contributions():
    exp = date(2026, 6, 19)
    strategy = group_open_strategies(
        [
            PositionLeg(symbol="SPY  260619P00500000", streamer_symbol=".SPY500P", underlying="SPY", expiration=exp, option_type="put", strike=500, quantity=-1, average_open_price=1.00, current_mark=0.80),
            PositionLeg(symbol="SPY  260619P00495000", streamer_symbol=".SPY495P", underlying="SPY", expiration=exp, option_type="put", strike=495, quantity=1, average_open_price=0.40, current_mark=0.30),
        ]
    )[0]

    assert strategy_live_pnl(strategy, {}) == 10.0


def single_option_leg(option_type="call", quantity=1, avg=0.50, mark=0.70) -> PositionLeg:
    exp = date(2026, 6, 19)
    suffix = "C" if option_type == "call" else "P"
    return PositionLeg(
        symbol=f"F    260619{suffix}00012000",
        streamer_symbol=f".F260619{suffix}12",
        underlying="F",
        expiration=exp,
        option_type=option_type,
        strike=12,
        quantity=quantity,
        average_open_price=avg,
        current_mark=mark,
    )


def test_single_leg_option_grouping_classifies_long_and_short_options():
    assert group_open_strategies([single_option_leg("call", 1)])[0].strategy == "long-call"
    assert group_open_strategies([single_option_leg("put", 1)])[0].strategy == "long-put"
    assert group_open_strategies([single_option_leg("call", -1)])[0].strategy == "short-call"
    assert group_open_strategies([single_option_leg("put", -1)])[0].strategy == "short-put"


def test_long_call_journal_uses_entry_debit_and_max_risk():
    strategy = group_open_strategies([single_option_leg("call", 1, avg=0.42, mark=0.50)])[0]
    trade = journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8))

    assert trade.strategy_type == "long-call"
    assert trade.entry_credit is None
    assert trade.entry_debit == 0.42
    assert trade.opening_side == "DEBIT"
    assert trade.max_risk == 42.0


def test_sync_journal_handles_long_call_without_entry_credit(monkeypatch, tmp_path):
    strategy = group_open_strategies([single_option_leg("call", 1, avg=0.42, mark=0.50)])[0]
    db_path = tmp_path / "journal.sqlite3"

    async def fake_get_account(session, settings, account_number):
        return SimpleNamespace(account_number="acct")

    async def fake_live_open_strategy_context(session, settings, source_account, quote_timeout):
        return (
            PortfolioState(net_liq=50_000, open_positions=1, open_risk=42),
            [strategy],
            {},
            {},
            {},
        )

    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    monkeypatch.setattr(checklist_module, "make_session", lambda settings: object())
    monkeypatch.setattr(checklist_module, "get_account", fake_get_account)
    monkeypatch.setattr(checklist_module, "live_open_strategy_context", fake_live_open_strategy_context)
    # These fixtures use fixed dates but model positions before expiry.
    monkeypatch.setattr(checklist_module, "expiry_has_passed", lambda expiration, now: False)

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False)))
    rows = journal_db.list_trades({"limit": 10}, db_path)

    assert len(rows) == 1
    assert rows[0].strategy_type == "long-call"
    assert rows[0].entry_credit is None
    assert rows[0].entry_debit == 0.42
    assert rows[0].opening_side == "DEBIT"


def closed_unknown_long_call_trade() -> JournalTrade:
    trade = journal_trade_from_strategy(
        group_open_strategies([single_option_leg("call", 1, avg=0.53, mark=0.53)])[0],
        "acct",
        date(2026, 5, 8),
    )
    return replace(
        trade,
        status="CLOSED",
        closed_at="2026-05-14T12:00:00+00:00",
        exit_credit=None,
        net_closing_cashflow=None,
        realised_pnl=None,
        realised_pnl_source="UNKNOWN",
    )


def spxw_history_record(
    symbol: str,
    action: str,
    quantity: int,
    price: float,
    executed_at: str,
    order_id: str,
    underlying: str | None = None,
) -> dict:
    raw = {
        "symbol": symbol,
        "action": action,
        "quantity": quantity,
        "price": price,
        "executed-at": executed_at,
        "ext-global-order-number": order_id,
    }
    if underlying:
        raw["underlying-symbol"] = underlying
    return {"raw": raw}


def spxw_settlement_record(
    symbol: str,
    subtype: str,
    quantity: int,
    net_value: float,
    executed_at: str,
    record_id: str,
    underlying: str | None = "SPX",
    action: str | None = None,
) -> dict:
    raw = {
        "id": record_id,
        "symbol": symbol,
        "action": action,
        "quantity": quantity,
        "net-value": net_value,
        "executed-at": executed_at,
        "transaction-sub-type": subtype,
        "description": f"{subtype} of {symbol}",
    }
    if underlying:
        raw["underlying-symbol"] = underlying
    return {"raw": raw}


def june_10_spxw_history_records() -> list[dict]:
    return [
        spxw_history_record("SPXW  260610P07360000", "Sell to Open", 1, 12.25, "2026-06-10T14:25:07+00:00", "474721951"),
        spxw_history_record("SPXW  260610P07355000", "Buy to Open", 1, 11.05, "2026-06-10T14:25:07+00:00", "474721951"),
        spxw_history_record("SPXW  260610P07360000", "Buy to Close", 1, 37.30, "2026-06-10T14:59:16+00:00", "474723008"),
        spxw_history_record("SPXW  260610P07355000", "Sell to Close", 1, 34.90, "2026-06-10T14:59:16+00:00", "474723008"),
        spxw_history_record("SPXW  260610C07360000", "Sell to Open", 1, 9.50, "2026-06-10T15:16:00+00:00", "474781552"),
        spxw_history_record("SPXW  260610C07365000", "Buy to Open", 1, 8.25, "2026-06-10T15:16:00+00:00", "474781552"),
        spxw_history_record("SPXW  260610C07365000", "Sell to Close", 1, 2.10, "2026-06-10T17:10:17+00:00", "474782276"),
        spxw_history_record("SPXW  260610C07360000", "Buy to Close", 1, 2.60, "2026-06-10T17:10:17+00:00", "474782276"),
    ]


def june_11_rutw_history_records() -> list[dict]:
    return [
        spxw_history_record("RUTW  260611P02855000", "Buy to Open", 1, 5.02, "2026-06-11T15:14:49.207000Z", "475168763", "RUT"),
        spxw_history_record("RUTW  260611P02860000", "Sell to Open", 1, 6.22, "2026-06-11T15:14:49.207000Z", "475168763", "RUT"),
        spxw_history_record("RUTW  260611P02855000", "Sell to Close", 1, 3.51, "2026-06-11T17:28:51.030000Z", "475169148", "RUT"),
        spxw_history_record("RUTW  260611P02860000", "Buy to Close", 1, 4.01, "2026-06-11T17:28:51.030000Z", "475169148", "RUT"),
    ]


def test_index_0dte_history_backfill_reconstructs_closed_intraday_spreads():
    trades, skipped = index_0dte_history_trades_from_records(june_10_spxw_history_records(), "acct", [])
    by_strategy = {trade.strategy_type: trade for trade in trades}

    assert skipped == 0
    assert set(by_strategy) == {"put-credit-spread", "call-credit-spread"}

    put = by_strategy["put-credit-spread"]
    assert put.symbol == "SPXW"
    assert put.expiration == "2026-06-10"
    assert put.dte_at_entry == 0
    assert put.opened_at == "2026-06-10T14:25:07+00:00"
    assert put.closed_at == "2026-06-10T14:59:16+00:00"
    assert put.strikes == "7360/7355P"
    assert put.entry_credit == 1.2
    assert put.exit_debit == 2.4
    assert put.net_opening_cashflow == 120.0
    assert put.net_closing_cashflow == -240.0
    assert put.realised_pnl == -120.0
    assert put.max_risk == 380.0
    assert put.realised_pnl_source == "FILL_RECONCILED"
    assert put.status == "CLOSED"

    call = by_strategy["call-credit-spread"]
    assert call.strikes == "7360/7365C"
    assert call.entry_credit == 1.25
    assert call.exit_debit == 0.5
    assert call.net_opening_cashflow == 125.0
    assert call.net_closing_cashflow == -50.0
    assert call.realised_pnl == 75.0
    assert call.max_risk == 375.0


def test_index_0dte_history_backfill_reconstructs_rutw_trade_as_rut():
    trades, skipped = index_0dte_history_trades_from_records(june_11_rutw_history_records(), "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    trade = trades[0]
    assert trade.symbol == "RUT"
    assert trade.strategy_type == "put-credit-spread"
    assert trade.expiration == "2026-06-11"
    assert trade.dte_at_entry == 0
    assert trade.opened_at == "2026-06-11T15:14:49+00:00"
    assert trade.closed_at == "2026-06-11T17:28:51+00:00"
    assert trade.strikes == "2860/2855P"
    assert trade.entry_credit == 1.2
    assert trade.exit_debit == 0.5
    assert trade.net_opening_cashflow == 120.0
    assert trade.net_closing_cashflow == -50.0
    assert trade.realised_pnl == 70.0
    assert trade.max_risk == 380.0
    assert "[RUT-0DTE]" in trade.tags


def test_index_0dte_history_backfill_reconstructs_cash_settled_spread():
    records = [
        spxw_history_record("SPXW  260617C07535000", "Sell to Open", 1, 43.75, "2026-06-17T14:49:30+00:00", "476800001", "SPX"),
        spxw_history_record("SPXW  260617C07545000", "Buy to Open", 1, 34.40, "2026-06-17T14:49:30+00:00", "476800001", "SPX"),
        spxw_settlement_record("SPXW  260617C07535000", "Cash Settled Assignment", 1, -5252.0, "2026-06-17T21:00:00Z", "settled-short", "SPX"),
        spxw_settlement_record("SPXW  260617C07545000", "Cash Settled Exercise", 1, 4242.0, "2026-06-17T21:00:00Z", "settled-long", "SPX"),
    ]

    trades, skipped = index_0dte_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    trade = trades[0]
    assert trade.symbol == "SPX"
    assert trade.strategy_type == "call-credit-spread"
    assert trade.expiration == "2026-06-17"
    assert trade.dte_at_entry == 0
    assert trade.opened_at == "2026-06-17T14:49:30+00:00"
    assert trade.closed_at == "2026-06-17T21:00:00+00:00"
    assert trade.strikes == "7535/7545C"
    assert trade.entry_credit == 9.35
    assert trade.exit_debit == 10.1
    assert trade.net_opening_cashflow == 935.0
    assert trade.net_closing_cashflow == -1010.0
    assert trade.realised_pnl == -75.0
    assert trade.max_risk == 65.0
    assert trade.realised_pnl_source == "CASH_SETTLED"
    assert trade.status == "CLOSED"


def test_index_0dte_history_backfill_books_cash_settlement_before_fees():
    records = [
        spxw_history_record("SPXW  260617C07535000", "Sell to Open", 1, 43.75, "2026-06-17T14:49:30+00:00", "476800001", "SPX"),
        spxw_history_record("SPXW  260617C07545000", "Buy to Open", 1, 34.40, "2026-06-17T14:49:30+00:00", "476800001", "SPX"),
        spxw_settlement_record("SPXW  260617C07535000", "Cash Settled Assignment", 1, -5257.0, "2026-06-17T21:00:00Z", "settled-short", "SPX"),
        spxw_settlement_record("SPXW  260617C07545000", "Cash Settled Exercise", 1, 4237.0, "2026-06-17T21:00:00Z", "settled-long", "SPX"),
    ]
    # Broker net-value includes the $5 settlement fee; the gross value does not.
    records[2]["raw"]["value"] = -5252.0
    records[3]["raw"]["value"] = 4242.0

    trades, _ = index_0dte_history_trades_from_records(records, "acct", [])

    assert trades[0].net_closing_cashflow == -1010.0
    assert trades[0].realised_pnl == -75.0


def test_index_0dte_history_backfill_imports_cash_settled_put_debit_spread():
    records = [
        spxw_history_record("SPXW  250821P06390000", "Buy to Open", 1, 14.65, "2025-08-21T14:13:12+00:00", "476900001", "SPX"),
        spxw_history_record("SPXW  250821P06385000", "Sell to Open", 1, 12.35, "2025-08-21T14:13:12+00:00", "476900001", "SPX"),
        spxw_settlement_record("SPXW  250821P06385000", "Cash Settled Assignment", 1, -1488.0, "2025-08-21T21:00:00Z", "settled-short", "SPX"),
        spxw_settlement_record("SPXW  250821P06390000", "Cash Settled Exercise", 1, 1978.0, "2025-08-21T21:00:00Z", "settled-long", "SPX"),
    ]
    records[2]["raw"]["value"] = -1483.0
    records[3]["raw"]["value"] = 1983.0

    trades, skipped = index_0dte_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    trade = trades[0]
    assert trade.strategy_type == "put-debit-spread"
    assert trade.strikes == "6390/6385P"
    assert trade.opening_side == "DEBIT"
    # $230 debit on a $5 wide spread: risk is the debit, best case is $500 - $230.
    assert trade.max_risk == 230.0
    assert trade.max_profit == 270.0
    assert trade.realised_pnl == 270.0
    assert trade.realised_pnl_source == "CASH_SETTLED"


def test_index_0dte_history_backfill_labels_shared_short_strike_condor_as_iron_fly():
    records = [
        spxw_history_record("SPXW  260604P07545000", "Sell to Open", 1, 9.00, "2026-06-04T14:11:04+00:00", "fly-open", "SPX"),
        spxw_history_record("SPXW  260604P07535000", "Buy to Open", 1, 5.00, "2026-06-04T14:11:04+00:00", "fly-open", "SPX"),
        spxw_history_record("SPXW  260604C07545000", "Sell to Open", 1, 8.75, "2026-06-04T14:11:04+00:00", "fly-open", "SPX"),
        spxw_history_record("SPXW  260604C07555000", "Buy to Open", 1, 4.00, "2026-06-04T14:11:04+00:00", "fly-open", "SPX"),
        spxw_history_record("SPXW  260604P07545000", "Buy to Close", 1, 10.00, "2026-06-04T16:57:13+00:00", "fly-close", "SPX"),
        spxw_history_record("SPXW  260604P07535000", "Sell to Close", 1, 4.00, "2026-06-04T16:57:13+00:00", "fly-close", "SPX"),
        spxw_history_record("SPXW  260604C07545000", "Buy to Close", 1, 6.00, "2026-06-04T16:57:13+00:00", "fly-close", "SPX"),
        spxw_history_record("SPXW  260604C07555000", "Sell to Close", 1, 1.25, "2026-06-04T16:57:13+00:00", "fly-close", "SPX"),
    ]

    trades, skipped = index_0dte_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert [(trade.strategy_type, trade.strikes) for trade in trades] == [("iron-fly", "7545/7535P 7545/7555C")]
    # $875 credit on a $10 wide fly.
    assert trades[0].max_risk == 125.0
    assert trades[0].realised_pnl == 875.0 - 1075.0

    # A closed row live sync recorded as an iron condor is the same trade, not a new one.
    synced = replace(trades[0], trade_id="synced-fly", strategy_type="iron-condor")
    again, skipped_again = index_0dte_history_trades_from_records(records, "acct", [synced])
    assert again == []
    assert skipped_again == 1


def test_index_0dte_history_backfill_reconstructs_expired_worthless_spread():
    records = [
        spxw_history_record("SPXW  260617P07300000", "Sell to Open", 1, 1.20, "2026-06-17T15:05:00+00:00", "476800002", "SPX"),
        spxw_history_record("SPXW  260617P07295000", "Buy to Open", 1, 0.40, "2026-06-17T15:05:00+00:00", "476800002", "SPX"),
        spxw_settlement_record("SPXW  260617P07300000", "Expiration", 1, 0.0, "2026-06-17T20:00:00Z", "expired-short", "SPX", "Buy to Close"),
        spxw_settlement_record("SPXW  260617P07295000", "Expiration", 1, 0.0, "2026-06-17T20:00:00Z", "expired-long", "SPX", "Sell to Close"),
    ]

    trades, skipped = index_0dte_history_trades_from_records(records, "acct", [])

    assert skipped == 0
    assert len(trades) == 1
    trade = trades[0]
    assert trade.symbol == "SPX"
    assert trade.strategy_type == "put-credit-spread"
    assert trade.strikes == "7300/7295P"
    assert trade.entry_credit == 0.8
    assert trade.exit_debit is None
    assert trade.exit_credit is None
    assert trade.net_opening_cashflow == 80.0
    assert trade.net_closing_cashflow == 0.0
    assert trade.realised_pnl == 80.0
    assert trade.realised_pnl_source == "EXPIRED"
    assert trade.status == "CLOSED"


def test_index_0dte_history_backfill_reconciles_butterfly_adjusted_spread_at_expiration():
    records = [
        spxw_history_record("RUTW  260720C02950000", "Sell to Open", 1, 9.07, "2026-07-20T14:45:11+00:00", "OPEN-RUT", "RUT"),
        spxw_history_record("RUTW  260720C02955000", "Buy to Open", 1, 6.37, "2026-07-20T14:45:11+00:00", "OPEN-RUT", "RUT"),
        spxw_history_record("RUTW  260720C02945000", "Buy to Open", 1, 16.10, "2026-07-20T18:13:53+00:00", "ADJUST-RUT", "RUT"),
        spxw_history_record("RUTW  260720C02950000", "Sell to Open", 1, 11.40, "2026-07-20T18:13:53+00:00", "ADJUST-RUT", "RUT"),
        spxw_settlement_record("RUTW  260720C02945000", "Expiration", 1, 0, "2026-07-20T20:00:00Z", "expired-2945", "RUT"),
        spxw_settlement_record("RUTW  260720C02950000", "Expiration", 2, 0, "2026-07-20T20:00:00Z", "expired-2950", "RUT"),
        spxw_settlement_record("RUTW  260720C02955000", "Expiration", 1, 0, "2026-07-20T20:00:00Z", "expired-2955", "RUT"),
    ]

    trades, skipped = index_0dte_history_trades_from_records(records, "acct", [])

    assert skipped == 1
    assert len(trades) == 1
    trade = trades[0]
    assert trade.strategy_type == "call-credit-spread"
    assert trade.strikes == "2950/2955C"
    assert trade.net_opening_cashflow == -200.0
    assert trade.net_closing_cashflow == 0.0
    assert trade.realised_pnl == -200.0
    assert trade.max_risk == 200.0
    assert trade.max_profit == 300.0
    assert "[BUTTERFLY-ADJUSTED]" in trade.tags
    assert "2945/2950/2955C butterfly" in trade.notes
    assert trade.realised_pnl_source == "EXPIRED"

    unknown_existing = replace(
        trade,
        trade_id="already-synced-rutw",
        opened_at="2026-07-20",
        symbol="RUTW",
        closed_at="2026-07-21T17:01:28+00:00",
        net_closing_cashflow=None,
        realised_pnl=None,
        realised_pnl_source="UNKNOWN",
        status="CLOSED",
        tags="",
        notes="",
    )
    repaired, repaired_skipped = index_0dte_history_trades_from_records(records, "acct", [unknown_existing])

    assert repaired_skipped == 1
    assert len(repaired) == 1
    assert repaired[0].trade_id == "already-synced-rutw"
    assert repaired[0].symbol == "RUTW"
    assert repaired[0].realised_pnl == -200.0
    assert "[BUTTERFLY-ADJUSTED]" in repaired[0].tags


def test_index_0dte_history_backfill_skips_existing_equivalent_trade():
    trades, _ = index_0dte_history_trades_from_records(june_10_spxw_history_records(), "acct", [])
    existing_call = next(trade for trade in trades if trade.strategy_type == "call-credit-spread")

    new_trades, skipped = index_0dte_history_trades_from_records(
        june_10_spxw_history_records(),
        "acct",
        [replace(existing_call, trade_id="already-synced")],
    )

    assert skipped == 1
    assert len(new_trades) == 1
    assert new_trades[0].strategy_type == "put-credit-spread"

    repeated, repeated_skipped = index_0dte_history_trades_from_records(
        june_10_spxw_history_records(),
        "acct",
        [existing_call],
    )

    assert repeated_skipped == 1
    assert len(repeated) == 1
    assert repeated[0].strategy_type == "put-credit-spread"


def test_index_0dte_history_backfill_skips_existing_rutw_alias_trade():
    trades, _ = index_0dte_history_trades_from_records(june_11_rutw_history_records(), "acct", [])
    existing = replace(trades[0], trade_id="already-synced-rutw", symbol="RUTW")

    new_trades, skipped = index_0dte_history_trades_from_records(june_11_rutw_history_records(), "acct", [existing])

    assert skipped == 1
    assert new_trades == []


def install_sync_journal_fakes(monkeypatch, strategies, db_path, fills, captured=None):
    async def fake_get_account(session, settings, account_number):
        return SimpleNamespace(account_number="acct")

    async def fake_live_open_strategy_context(session, settings, source_account, quote_timeout):
        return (
            PortfolioState(net_liq=50_000, open_positions=len(strategies), open_risk=42),
            strategies,
            {},
            {},
            {},
        )

    async def fake_fetch_recent_closing_fills(session, account, trades, debug=False, start_date=None, end_date=None):
        if captured is not None:
            captured.append(
                {
                    "trades": trades,
                    "debug": debug,
                    "start_date": start_date,
                    "end_date": end_date,
                }
            )
        return fills

    async def fake_backfill_index_0dte_history_trades(session, account, source_account, days, debug=False):
        return (0, 0)

    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    monkeypatch.setattr(checklist_module, "make_session", lambda settings: object())
    monkeypatch.setattr(checklist_module, "get_account", fake_get_account)
    monkeypatch.setattr(checklist_module, "live_open_strategy_context", fake_live_open_strategy_context)
    # These fixtures use fixed dates but model positions before expiry.
    monkeypatch.setattr(checklist_module, "expiry_has_passed", lambda expiration, now: False)
    monkeypatch.setattr(checklist_module, "fetch_recent_closing_fills", fake_fetch_recent_closing_fills)
    monkeypatch.setattr(checklist_module, "backfill_index_0dte_history_trades", fake_backfill_index_0dte_history_trades)


def gm_iron_condor(put_short=70, put_long=67.5, call_short=82.5, call_long=85, put_avg=(0.55, 0.20), call_avg=(0.50, 0.00)):
    exp = date(2026, 6, 19)
    legs = [
        PositionLeg(symbol=f"GM   260619P{int(put_short * 1000):08d}", streamer_symbol=f".GMP{put_short}", underlying="GM", expiration=exp, option_type="put", strike=put_short, quantity=-1, average_open_price=put_avg[0], current_mark=put_avg[0]),
        PositionLeg(symbol=f"GM   260619P{int(put_long * 1000):08d}", streamer_symbol=f".GMP{put_long}", underlying="GM", expiration=exp, option_type="put", strike=put_long, quantity=1, average_open_price=put_avg[1], current_mark=put_avg[1]),
        PositionLeg(symbol=f"GM   260619C{int(call_short * 1000):08d}", streamer_symbol=f".GMC{call_short}", underlying="GM", expiration=exp, option_type="call", strike=call_short, quantity=-1, average_open_price=call_avg[0], current_mark=call_avg[0]),
        PositionLeg(symbol=f"GM   260619C{int(call_long * 1000):08d}", streamer_symbol=f".GMC{call_long}", underlying="GM", expiration=exp, option_type="call", strike=call_long, quantity=1, average_open_price=call_avg[1], current_mark=call_avg[1]),
    ]
    return group_open_strategies(legs)[0]


def test_sync_journal_rolled_iron_condor_remains_adjusted(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    original = gm_iron_condor()
    adjusted = gm_iron_condor(put_short=72, put_long=70, put_avg=(0.80, 0.35))
    trade = journal_trade_from_strategy(original, "acct", date(2026, 5, 8))
    journal_db.upsert_trade(trade, db_path)
    fills = [
        ClosingFill("GM", date(2026, 6, 19), "put", 70, "Buy to Close", 1, 0.35, datetime(2026, 5, 12, 14, 30, tzinfo=timezone.utc)),
        ClosingFill("GM", date(2026, 6, 19), "put", 67.5, "Sell to Close", 1, 0.10, datetime(2026, 5, 12, 14, 30, tzinfo=timezone.utc)),
    ]
    install_sync_journal_fakes(monkeypatch, [adjusted], db_path, fills)

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False, debug_adjustments=False)))
    row = journal_db.get_trade(trade.trade_id, db_path)
    events = journal_db.list_trade_events(trade.trade_id, db_path)

    assert row is not None
    assert row.status == "ADJUSTED"
    assert row.trade_id == trade.trade_id
    assert "82.5/85C" in row.strikes
    assert "72/70P" in row.strikes
    assert len(events) == 1
    assert events[0].event_type == "ROLL"
    assert "67.5" in events[0].legs_closed
    assert "72" in events[0].legs_opened
    assert events[0].realised_pnl == 10.0
    assert row.realised_pnl == 10.0


def test_adjusted_lifecycle_pnl_adds_realised_adjustment_and_live_pnl():
    original = gm_iron_condor()
    adjusted = gm_iron_condor(put_short=72, put_long=70, put_avg=(0.80, 0.35))
    trade = replace(journal_trade_from_strategy(original, "acct", date(2026, 5, 8)), status="ADJUSTED", realised_pnl=30.0, legs_json=checklist_module.journal_leg_payload(adjusted), strikes=checklist_module.strategy_strikes(adjusted))
    live = journal_live_pnl_for_strategy(trade, adjusted, {}, "acct")

    assert live.pnl == 0.0
    assert journal_live_pnl_text(trade, {trade.trade_id: live}) == "+$30 lifecycle (+$30 adj, +$0 live)"


def test_unknown_adjustment_pnl_keeps_trade_adjusted_and_stats_exclude_expectancy(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    original = gm_iron_condor()
    adjusted = gm_iron_condor(put_short=72, put_long=70, put_avg=(0.80, 0.35))
    trade = journal_trade_from_strategy(original, "acct", date(2026, 5, 8))
    journal_db.upsert_trade(trade, db_path)
    install_sync_journal_fakes(monkeypatch, [adjusted], db_path, [])

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False, debug_adjustments=False)))
    row = journal_db.get_trade(trade.trade_id, db_path)
    block = stat_block([row])

    assert row is not None
    assert row.status == "ADJUSTED"
    assert row.realised_pnl is None
    assert "[ADJUSTMENT-PNL-UNKNOWN]" in row.tags
    assert block.open_trades == 1
    assert block.expectancy is None


def test_full_close_still_marks_closed_when_no_related_legs(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    trade = journal_trade_from_strategy(gm_iron_condor(), "acct", date(2026, 5, 8))
    journal_db.upsert_trade(trade, db_path)
    install_sync_journal_fakes(monkeypatch, [], db_path, [])

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False, debug_adjustments=False)))
    row = journal_db.get_trade(trade.trade_id, db_path)

    assert row is not None
    assert row.status == "CLOSED"


def test_different_expiration_does_not_merge_as_adjustment(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    trade = journal_trade_from_strategy(gm_iron_condor(), "acct", date(2026, 5, 8))
    journal_db.upsert_trade(trade, db_path)
    new_strategy = gm_iron_condor()
    new_strategy = new_strategy.model_copy(update={"expiration": date(2026, 7, 17), "legs": [leg.model_copy(update={"expiration": date(2026, 7, 17)}) for leg in new_strategy.legs]})
    install_sync_journal_fakes(monkeypatch, [new_strategy], db_path, [])

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False, debug_adjustments=False)))
    rows = journal_db.list_trades({"limit": 10}, db_path)

    assert {row.expiration for row in rows} == {"2026-06-19", "2026-07-17"}
    assert journal_db.get_trade(trade.trade_id, db_path).status == "CLOSED"


def test_sync_journal_keeps_original_open_date_for_tracked_open_trade(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    trade = journal_trade_from_strategy(gm_iron_condor(), "acct", date(2026, 5, 8))
    trade = replace(trade, opened_at="2026-05-08T14:30:00+00:00")
    journal_db.upsert_trade(trade, db_path)
    install_sync_journal_fakes(monkeypatch, [gm_iron_condor()], db_path, [])

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False, debug_adjustments=False)))
    row = journal_db.get_trade(trade.trade_id, db_path)

    assert row.status == "OPEN"
    assert row.opened_at == "2026-05-08T14:30:00+00:00"
    assert row.dte_at_entry == trade.dte_at_entry


def test_manual_adjustment_pnl_repair_updates_lifecycle_pnl(tmp_path, monkeypatch):
    db_path = tmp_path / "journal.sqlite3"
    trade = replace(journal_trade_from_strategy(gm_iron_condor(), "acct", date(2026, 5, 8)), status="ADJUSTED", tags="[ADJUSTMENT-PNL-UNKNOWN]")
    journal_db.upsert_trade(trade, db_path)
    event_id = journal_db.add_trade_event(
        checklist_module.TradeEvent(None, trade.trade_id, "2026-05-12T14:30:00+00:00", "ROLL", realised_pnl=None),
        db_path,
    )
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)

    checklist_module.set_journal_adjustment_pnl(SimpleNamespace(event_id=event_id, realised_pnl=12.0))
    row = journal_db.get_trade(trade.trade_id, db_path)
    event = journal_db.get_trade_event(event_id, db_path)

    assert event.realised_pnl == 12.0
    assert row.realised_pnl == 12.0
    assert "[ADJUSTMENT-PNL-UNKNOWN]" not in row.tags


def test_split_closed_unknown_and_open_same_expiration_is_repaired(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    old_trade = replace(
        journal_trade_from_strategy(gm_iron_condor(), "acct", date(2026, 5, 8)),
        status="CLOSED",
        closed_at="2026-05-12T14:30:00+00:00",
        realised_pnl=None,
        realised_pnl_source="UNKNOWN",
        net_closing_cashflow=None,
        exit_credit=None,
        exit_debit=None,
    )
    current = gm_iron_condor(put_short=72, put_long=70, put_avg=(0.80, 0.35))
    journal_db.upsert_trade(old_trade, db_path)
    install_sync_journal_fakes(monkeypatch, [current], db_path, [])

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False, debug_adjustments=False)))
    repaired = journal_db.get_trade(old_trade.trade_id, db_path)
    current_row = journal_db.get_trade(journal_trade_from_strategy(current, "acct", date.today()).trade_id, db_path)
    events = journal_db.list_trade_events(old_trade.trade_id, db_path)

    assert repaired.status == "ADJUSTED"
    assert "[ADJ-PNL-UNKNOWN]" in repaired.tags
    assert "possible adjustment/roll linked to open trade" in repaired.notes
    assert current_row is not None
    assert current_row.status == "OPEN"
    assert events[0].event_type == "POSSIBLE_ADJUSTMENT"
    assert events[0].linked_trade_id == current_row.trade_id
    assert journal_live_pnl_text(repaired, {}) != "UNKNOWN [NO CLOSE FILL]"


def test_split_repair_does_not_merge_different_expiration(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    old_trade = replace(journal_trade_from_strategy(gm_iron_condor(), "acct", date(2026, 5, 8)), status="CLOSED", closed_at="2026-05-12", realised_pnl=None, realised_pnl_source="UNKNOWN")
    new_strategy = gm_iron_condor()
    new_strategy = new_strategy.model_copy(update={"expiration": date(2026, 7, 17), "legs": [leg.model_copy(update={"expiration": date(2026, 7, 17)}) for leg in new_strategy.legs]})
    journal_db.upsert_trade(old_trade, db_path)
    install_sync_journal_fakes(monkeypatch, [new_strategy], db_path, [])

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False, debug_adjustments=False)))
    row = journal_db.get_trade(old_trade.trade_id, db_path)

    assert row.status == "CLOSED"
    assert "[POSSIBLE-ADJUSTMENT]" not in row.tags
    assert not journal_db.list_trade_events(old_trade.trade_id, db_path)


def test_split_repair_same_expiration_unrelated_family_goes_review(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    old_trade = replace(journal_trade_from_strategy(gm_iron_condor(), "acct", date(2026, 5, 8)), status="CLOSED", closed_at="2026-05-12", realised_pnl=None, realised_pnl_source="UNKNOWN")
    long_call = group_open_strategies([PositionLeg(symbol="GM   260619C00090000", streamer_symbol=".GMC90", underlying="GM", expiration=date(2026, 6, 19), option_type="call", strike=90, quantity=1, average_open_price=0.40)])[0]
    journal_db.upsert_trade(old_trade, db_path)
    install_sync_journal_fakes(monkeypatch, [long_call], db_path, [])

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False, debug_adjustments=False)))
    row = journal_db.get_trade(old_trade.trade_id, db_path)
    events = journal_db.list_trade_events(old_trade.trade_id, db_path)

    assert row.status == "REVIEW"
    assert "[POSSIBLE-ADJUSTMENT]" in row.tags
    assert events[0].event_type == "POSSIBLE_ADJUSTMENT"


def test_debug_adjustments_prints_split_lifecycle_repair_decision(monkeypatch, tmp_path, capsys):
    db_path = tmp_path / "journal.sqlite3"
    old_trade = replace(journal_trade_from_strategy(gm_iron_condor(), "acct", date(2026, 5, 8)), status="CLOSED", closed_at="2026-05-12", realised_pnl=None, realised_pnl_source="UNKNOWN")
    current = gm_iron_condor(put_short=72, put_long=70, put_avg=(0.80, 0.35))
    journal_db.upsert_trade(old_trade, db_path)
    install_sync_journal_fakes(monkeypatch, [current], db_path, [])

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False, debug_adjustments=True)))
    output = capsys.readouterr().out

    assert "Split lifecycle repair candidates: 1" in output
    assert f"old_trade_id {old_trade.trade_id}" in output
    assert "new_trade_id" in output
    assert "decision MERGED_ADJUSTMENT" in output
    assert "reason same symbol/expiration" in output


def linked_adjusted_parent_and_current(db_path):
    original = gm_iron_condor()
    current = gm_iron_condor(put_short=72, put_long=70, put_avg=(0.80, 0.35))
    parent = replace(
        journal_trade_from_strategy(original, "acct", date(2026, 5, 8)),
        status="ADJUSTED",
        closed_at=None,
        tags="[ADJ-PNL-UNKNOWN]",
        realised_pnl=None,
    )
    current_trade = journal_trade_from_strategy(current, "acct", date.today())
    journal_db.upsert_trade(parent, db_path)
    journal_db.upsert_trade(current_trade, db_path)
    journal_db.add_trade_event(
        checklist_module.TradeEvent(
            None,
            parent.trade_id,
            "2026-05-12T14:30:00+00:00",
            "POSSIBLE_ADJUSTMENT",
            legs_closed=parent.legs_json,
            legs_opened=current_trade.legs_json,
            linked_trade_id=current_trade.trade_id,
            notes=f"possible adjustment/roll linked to open trade {current_trade.trade_id}",
        ),
        db_path,
    )
    return parent, current_trade, current


def test_journal_header_includes_adjusted_count_and_excludes_unknown_adjustment_from_realised(tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    parent, current_trade, _ = linked_adjusted_parent_and_current(db_path)
    closed = sample_journal_trade("CLOSED", symbol="GM", strategy="iron-condor", pnl=50.0)
    journal_db.upsert_trade(closed, db_path)

    block = stat_block(journal_db.list_trades({"limit": 10}, db_path))

    assert block.open_trades == 1
    assert block.adjusted_trades == 1
    assert block.closed_trades == 1
    assert block.total_realised_pnl == 50.0
    assert parent.realised_pnl is None
    assert current_trade.status == "OPEN"


def test_adjusted_parent_linked_display_labels_current_structure(tmp_path, monkeypatch):
    db_path = tmp_path / "journal.sqlite3"
    parent, current_trade, current_strategy = linked_adjusted_parent_and_current(db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    live = journal_live_pnl_for_strategy(current_trade, current_strategy, {}, "acct")
    live = live.model_copy(update={"pnl": -92.0, "pnl_pct": -1.10})

    assert "linked open credit $0.95" in checklist_module.journal_current_text(parent)
    assert current_trade.trade_id in checklist_module.journal_current_text(parent)
    assert checklist_module.journal_risk_text(parent) == "current $155"
    text = journal_live_pnl_text(parent, {current_trade.trade_id: live})
    assert "Live P/L -$92" in text
    assert "Adjustment P/L UNKNOWN" in text
    assert "Lifecycle P/L UNKNOWN [ADJ-PNL-UNKNOWN]" in text


def test_current_open_adjusted_structure_still_shows_live_pnl(tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    _, current_trade, current_strategy = linked_adjusted_parent_and_current(db_path)
    live = journal_live_pnl_for_strategy(current_trade, current_strategy, {}, "acct").model_copy(update={"pnl": -92.0, "pnl_pct": -1.10})

    assert journal_live_pnl_text(current_trade, {current_trade.trade_id: live}) == "-$92 (-110%) live"


def test_show_journal_header_and_linked_adjustment_output(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "journal.sqlite3"
    parent, current_trade, current_strategy = linked_adjusted_parent_and_current(db_path)
    monkeypatch.setattr(checklist_module, "DB_PATH", db_path)
    live = journal_live_pnl_for_strategy(current_trade, current_strategy, {}, "acct").model_copy(update={"pnl": -92.0, "pnl_pct": -1.10})

    async def fake_live_rows(args, trades):
        return {current_trade.trade_id: live}

    monkeypatch.setattr(checklist_module, "live_journal_rows", fake_live_rows)

    asyncio.run(
        checklist_module.show_journal(
            SimpleNamespace(
                open=False,
                closed=False,
                symbol="GM",
                strategy=None,
                days=None,
                limit=10,
                only_winners=False,
                only_losers=False,
                account=None,
                quote_timeout=0,
                debug_live_pnl=False,
                show_ids=False,
                json=False,
                telegram=False,
            )
        )
    )
    output = capsys.readouterr().out

    assert "OPEN 1 | ADJUSTED 1 | CLOSED 0" in output
    assert "ADJUSTED" in output


def test_sync_journal_retries_closed_unknown_trades(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    trade = replace(closed_unknown_long_call_trade(), source_account=None)
    journal_db.upsert_trade(trade, db_path)
    captured = []
    install_sync_journal_fakes(monkeypatch, [], db_path, [], captured)

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False)))

    assert len(captured) == 1
    assert captured[0]["trades"][0].trade_id == trade.trade_id
    assert captured[0]["start_date"] == date(2026, 5, 7)
    assert captured[0]["end_date"] >= date.today()


def test_existing_closed_unknown_long_call_reconciles_with_matching_stc_fill(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    trade = closed_unknown_long_call_trade()
    journal_db.upsert_trade(trade, db_path)
    fills = [
        ClosingFill(
            underlying="F",
            expiration=date(2026, 6, 19),
            option_type="call",
            strike=12,
            action="sell",
            quantity=1,
            price=0.71,
            executed_at=datetime(2026, 5, 14, 14, 30, tzinfo=timezone.utc),
        )
    ]
    install_sync_journal_fakes(monkeypatch, [], db_path, fills)

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False)))
    row = journal_db.get_trade(trade.trade_id, db_path)

    assert row is not None
    assert row.status == "CLOSED"
    assert row.exit_credit == 0.71
    assert row.net_closing_cashflow == 71.0
    assert row.realised_pnl == 18.0
    assert row.realised_pnl_source == "FILL_RECONCILED"


def test_closed_unknown_long_call_stays_unknown_without_matching_fill(monkeypatch, tmp_path):
    db_path = tmp_path / "journal.sqlite3"
    trade = closed_unknown_long_call_trade()
    journal_db.upsert_trade(trade, db_path)
    install_sync_journal_fakes(monkeypatch, [], db_path, [])

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=False)))
    row = journal_db.get_trade(trade.trade_id, db_path)

    assert row is not None
    assert row.status == "CLOSED"
    assert row.net_closing_cashflow is None
    assert row.realised_pnl is None
    assert row.realised_pnl_source == "UNKNOWN"


def test_sync_journal_debug_reports_closed_unknown_repair_attempt(monkeypatch, tmp_path, capsys):
    db_path = tmp_path / "journal.sqlite3"
    trade = closed_unknown_long_call_trade()
    journal_db.upsert_trade(trade, db_path)
    install_sync_journal_fakes(monkeypatch, [], db_path, [])

    asyncio.run(sync_journal(SimpleNamespace(account=None, quote_timeout=0, debug=False, debug_fills=True)))
    output = capsys.readouterr().out

    assert "Closed unknown trades needing repair: 1" in output
    assert f"trade_id {trade.trade_id}" in output
    assert "symbol F" in output
    assert "strategy long-call" in output
    assert "stored legs long 1 2026-06-19 12 CALL" in output
    assert "searched date range 2026-05-07 through" in output
    assert "candidate fills found 0" in output
    assert "match result NO MATCH" in output
    assert "failure reason no matching closing fills" in output


def test_journal_parser_supports_show_ids():
    args = build_parser().parse_args(["journal", "--show-ids"])

    assert args.show_ids is True


def test_legacy_not_null_entry_credit_schema_is_rebuilt_for_debit_trade(tmp_path):
    db_path = tmp_path / "legacy.sqlite3"
    with journal_db.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                strategy TEXT NOT NULL,
                expiration TEXT NOT NULL,
                opened_at TEXT NOT NULL,
                closed_at TEXT,
                quantity INTEGER NOT NULL DEFAULT 1,
                entry_credit REAL NOT NULL,
                exit_debit REAL,
                max_risk REAL NOT NULL,
                legs_json TEXT NOT NULL DEFAULT '[]',
                notes TEXT NOT NULL DEFAULT '',
                trade_id TEXT,
                strategy_type TEXT,
                dte_at_entry INTEGER,
                strikes TEXT,
                realised_pnl REAL,
                pnl_pct_of_max REAL,
                winner INTEGER,
                status TEXT,
                tags TEXT DEFAULT '',
                source_account TEXT,
                underlying_price_entry REAL,
                underlying_price_exit REAL,
                ivr_entry REAL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO trades (
                symbol, strategy, expiration, opened_at, quantity, entry_credit, max_risk,
                trade_id, strategy_type, status, strikes
            )
            VALUES ('SPY', 'put-credit-spread', '2026-06-19', '2026-05-08', 1, 1.0, 400, 'old', 'put-credit-spread', 'OPEN', '500/495P')
            """
        )
    trade = journal_trade_from_strategy(
        group_open_strategies([single_option_leg("call", 1, avg=0.42, mark=0.50)])[0],
        "acct",
        date(2026, 5, 8),
    )

    journal_db.upsert_trade(trade, db_path)
    info = {row["name"]: row for row in journal_db.connect(db_path).execute("PRAGMA table_info(trades)").fetchall()}
    rows = journal_db.list_trades({"limit": 10}, db_path)

    assert int(info["entry_credit"]["notnull"]) == 0
    assert int(info["max_risk"]["notnull"]) == 0
    assert any(row.trade_id == "old" for row in rows)
    debit = next(row for row in rows if row.strategy_type == "long-call")
    assert debit.entry_credit is None
    assert debit.entry_debit == 0.42


def test_long_call_live_pnl_and_journal_text_uses_debit_basis():
    strategy = group_open_strategies([single_option_leg("call", 1, avg=0.50, mark=0.70)])[0]
    trade = journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8))
    quotes = {".F260619C12": QuotePoint(symbol=".F260619C12", bid=0.70, ask=0.72)}
    row = journal_live_pnl_for_strategy(trade, strategy, quotes, "acct")

    assert strategy_live_pnl(strategy, quotes) == 20.0
    assert row.pnl == 20.0
    assert row.pnl_pct == 0.40
    assert journal_live_pnl_text(trade, {trade.trade_id: row}) == "+$20 (+40%) live"
    assert journal_entry_text(trade) == "entry debit $0.50"


def test_long_call_journal_display_does_not_show_premium_capture(capsys):
    trade = sample_journal_trade(strategy="long-call", pnl=20.0)
    trade = JournalTrade(**{**trade.__dict__, "entry_credit": None, "entry_debit": 0.50, "opening_side": "DEBIT"})

    assert premium_capture(trade) is None
    assert return_on_debit(trade) == 0.4


def test_stats_separate_debit_return_from_credit_premium_capture():
    credit = sample_journal_trade(trade_id="credit", strategy="put-credit-spread", pnl=50.0)
    debit = JournalTrade(
        **{
            **sample_journal_trade(trade_id="debit", strategy="long-call", pnl=20.0).__dict__,
            "entry_credit": None,
            "entry_debit": 0.50,
            "opening_side": "DEBIT",
        }
    )
    stats = group_stats([credit, debit], "strategy")

    assert stats["put-credit-spread"].average_premium_capture == 0.5
    assert stats["put-credit-spread"].average_return_on_debit is None
    assert stats["long-call"].average_premium_capture is None
    assert stats["long-call"].average_return_on_debit == 0.4


def test_unknown_complex_journal_does_not_crash():
    exp = date(2026, 6, 19)
    legs = [
        PositionLeg(symbol="F    260619C00012000", streamer_symbol=".F12C", underlying="F", expiration=exp, option_type="call", strike=12, quantity=1, average_open_price=0.50),
        PositionLeg(symbol="F    260619C00013000", streamer_symbol=".F13C", underlying="F", expiration=exp, option_type="call", strike=13, quantity=1, average_open_price=0.25),
    ]
    strategy = group_open_strategies(legs)[0]
    trade = journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8))

    assert strategy.strategy == "unknown-complex"
    assert trade.max_risk is None
    assert "[REVIEW]" in trade.tags


def test_monitor_handles_long_call_without_short_strike_proximity():
    strategy = group_open_strategies([single_option_leg("call", 1, avg=0.50, mark=0.70)])[0]
    quotes = {".F260619C12": QuotePoint(symbol=".F260619C12", bid=0.70, ask=0.72)}
    row = monitor_row(strategy, quotes, {}, {"F": 12.50}, date(2026, 5, 13))

    assert row.strategy == "long-call"
    assert row.threat == "n/a"
    assert row.max_risk == 50.0
    assert row.pnl == 20.0
    assert row.pnl_pct == 0.40


def test_short_single_options_are_review_without_defined_risk():
    short_call = group_open_strategies([single_option_leg("call", -1, avg=1.00, mark=0.80)])[0]
    short_put = group_open_strategies([single_option_leg("put", -1, avg=1.00, mark=0.80)])[0]

    assert short_call.max_loss is None
    assert short_put.max_loss is None
    assert monitor_row(short_call, {}, {}, {"F": 12}, date(2026, 5, 13)).status == "REVIEW"
    assert monitor_row(short_put, {}, {}, {"F": 12}, date(2026, 5, 13)).status == "REVIEW"


def test_live_close_debit_short_put_spread_winning_twenty_five_dollars():
    exp = date(2026, 6, 19)
    strategy = group_open_strategies(
        [
            PositionLeg(symbol="SPY  260619P00500000", streamer_symbol=".SPY500P", underlying="SPY", expiration=exp, option_type="put", strike=500, quantity=-1, average_open_price=0.60, current_mark=0.40),
            PositionLeg(symbol="SPY  260619P00495000", streamer_symbol=".SPY495P", underlying="SPY", expiration=exp, option_type="put", strike=495, quantity=1, average_open_price=0.0, current_mark=0.05),
        ]
    )[0]
    trade = JournalTrade(
        trade_id="T",
        opened_at="2026-05-08",
        closed_at=None,
        symbol="SPY",
        strategy_type="put-credit-spread",
        expiration="2026-06-19",
        dte_at_entry=42,
        quantity=1,
        strikes="500/495P",
        entry_credit=0.60,
        exit_debit=None,
        max_risk=440,
        realised_pnl=None,
        pnl_pct_of_max=None,
        winner=None,
        status="OPEN",
    )
    quotes = {
        ".SPY500P": QuotePoint(symbol=".SPY500P", bid=0.39, ask=0.40),
        ".SPY495P": QuotePoint(symbol=".SPY495P", bid=0.05, ask=0.06),
    }
    row = journal_live_pnl_for_strategy(trade, strategy, quotes, "acct")

    assert live_close_debit(strategy, quotes) == 0.35
    assert row.pnl == 25.0


def test_live_pnl_multiplier_applied_once_only():
    strategy = monitor_put_spread()
    trade = journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8))
    row = journal_live_pnl_for_strategy(trade, strategy, monitor_quotes(), "acct")

    assert row.pnl == 60.0
    assert row.pnl != 6000.0


def test_live_pnl_does_not_use_max_risk():
    strategy = monitor_put_spread()
    trade = journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8))
    trade = JournalTrade(**{**trade.__dict__, "max_risk": 999999.0})
    row = journal_live_pnl_for_strategy(trade, strategy, monitor_quotes(), "acct")

    assert row.pnl == 60.0


def test_monitor_and_journal_live_pnl_use_same_helper():
    strategy = monitor_put_spread()
    trade = journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8))
    monitor = monitor_row(strategy, monitor_quotes(), {}, {"SPY": 530}, date(2026, 5, 8))
    journal = journal_live_pnl_for_strategy(trade, strategy, monitor_quotes(), "acct")

    assert monitor.pnl == journal.pnl == strategy_live_pnl(strategy, monitor_quotes())


def test_live_pnl_uses_mid_when_natural_is_materially_wide():
    strategy = monitor_put_spread()
    trade = JournalTrade(**{**journal_trade_from_strategy(strategy, "acct", date(2026, 5, 8)).__dict__, "entry_credit": 1.77})
    quotes = {
        ".SPY500P": QuotePoint(symbol=".SPY500P", bid=9.45, ask=10.20),
        ".SPY495P": QuotePoint(symbol=".SPY495P", bid=7.70, ask=8.35),
    }
    row = journal_live_pnl_for_strategy(trade, strategy, quotes, "acct")

    assert row.close_debit == 1.8
    assert row.pnl == -80.0


@pytest.mark.parametrize("fails", [False, True])
def test_sync_journal_refreshes_fee_evidence_and_warns_on_failure(monkeypatch, tmp_path, fails):
    db_path = tmp_path / "journal.sqlite3"
    install_sync_journal_fakes(monkeypatch, [gm_iron_condor()], db_path, [])
    calls = []

    async def fake_refresh(session, account, source_account, days):
        calls.append((source_account, days))
        if fails:
            raise RuntimeError("offline")
        return 4

    async def fake_other_backfill(*_args):
        return 0, 0

    monkeypatch.setattr(checklist_module, "refresh_fee_evidence", fake_refresh)
    monkeypatch.setattr(checklist_module, "backfill_other_history_trades", fake_other_backfill)
    outcome = asyncio.run(sync_journal(SimpleNamespace(
        account=None, quote_timeout=0, debug=False, other_history_backfill_days=365,
    )))

    assert calls == [("acct", 365)]
    assert outcome.status == ("warning" if fails else "success")
    assert ("Fee evidence refresh failed" in outcome.message) is fails
    assert len(journal_db.list_trades({"limit": 10}, db_path)) == 1
