"""Read-only data for the All Other Trades dashboard JSON endpoints."""

from __future__ import annotations

import json
import re
import sqlite3
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict
from datetime import date, timezone
from math import isfinite
from pathlib import Path

from journal import db, csv_evidence
from journal.models import JournalTrade, TradeEvent, TradeMark
from journal.stats import (
    close_date,
    dte_remaining_at_close,
    holding_days,
    is_marker_excluded,
    is_rolled_defined_risk,
    premium_capture,
)
from tasty.history_normalization import settlement_fill
from tasty.other_trades.fees import FEE_FIELDS, FeeMatch, csv_fee_match, match_trade_fees, parse_legs
from tasty.other_trades.performance import default_vix_history_path, other_trade_has_undefined_risk
from tasty.other_trades.rows import (
    dashboard_account_for_rows,
    journal_date,
    journal_expiration_date,
    other_trades_rows,
    parse_opened_at,
)
from tasty.vix import VixBar, load_vix_history, vix_regime

TERMINAL_STATUSES = {"CLOSED", "EXPIRED"}

CONFIRMED_ROLL_ADJUST_EVENT_TYPES = {
    "ROLL",
    "ROLLED",
    "ADJUST",
    "ADJUSTMENT",
    "ADJUSTED",
    "ROLL_OPEN",
    "ROLL_CLOSE",
}
ROLL_ADJUST_TAGS = {"ROLLED", "ROLL", "ADJUSTED", "ADJUSTMENT"}

BULLISH_STRATEGIES = {
    "put-credit-spread",
    "bull-put-spread",
    "call-debit-spread",
    "bull-call-spread",
    "long-call",
    "short-put",
    "cash-secured-put",
    "covered-call",
    "jade-lizard",
    "zebra-call",
    "poor-mans-covered-call",
    "pmcc",
    "synthetic-long",
    "risk-reversal-bullish",
}
BEARISH_STRATEGIES = {
    "call-credit-spread",
    "bear-call-spread",
    "put-debit-spread",
    "bear-put-spread",
    "long-put",
    "short-call",
    "reverse-jade-lizard",
    "synthetic-short",
    "risk-reversal-bearish",
}
NEUTRAL_STRATEGIES = {
    "iron-condor",
    "iron-butterfly",
    "short-strangle",
    "long-strangle",
    "strangle",
    "short-straddle",
    "long-straddle",
    "straddle",
    "butterfly",
    "calendar",
    "calendar-spread",
    "call-calendar",
    "put-calendar",
    "diagonal",
    "diagonal-spread",
    "call-diagonal",
    "put-diagonal",
    "double-diagonal",
    "condor",
    "box-spread",
}


class VixContext:
    def __init__(self, history: dict[date, VixBar], today: date) -> None:
        self.history = history
        self.days = sorted(history)
        self.today = today

    def for_trade(self, trade: JournalTrade) -> dict:
        opened = journal_date(trade.opened_at)
        closed = close_date(trade)
        end = closed or (self.today if trade.status not in TERMINAL_STATUSES else None)
        start_index = bisect_left(self.days, opened) if opened else 0
        prior_day = self.days[start_index - 1] if start_index else None
        prior_close = None
        # Allow weekends and market holidays while flagging stale or missing history.
        if prior_day and (opened - prior_day).days <= 4:
            close = self.history[prior_day].close
            if isfinite(close):
                prior_close = close

        end_index = bisect_right(self.days, end) if end else 0
        bars = [
            self.history[day] for day in self.days[start_index:end_index]
            if opened and self.history[day].high is not None and self.history[day].low is not None
            and isfinite(self.history[day].high) and isfinite(self.history[day].low)
        ]
        return {
            "entry_vix_prior_close": prior_close,
            "entry_vix_date": prior_day.isoformat() if prior_close is not None else None,
            "entry_vix_regime": vix_regime(prior_close),
            "hold_vix_high": max((bar.high for bar in bars), default=None),
            "hold_vix_low": min((bar.low for bar in bars), default=None),
            "hold_vix_observations": len(bars),
        }


def _finite_number(value: float | None) -> float | None:
    if value is None or not isfinite(value):
        return None
    return float(value)


def _is_roll_or_adjust_event(event: TradeEvent) -> bool:
    event_type = (event.event_type or "").strip().upper()
    return event_type in CONFIRMED_ROLL_ADJUST_EVENT_TYPES


def _is_tentative_adjustment_note(notes: str | None) -> bool:
    lower = (notes or "").lower()
    return "possible adjustment" in lower or "possible roll" in lower


def _parse_utc_hour(raw: str | None) -> int | None:
    if not raw or ("T" not in raw and ":" not in raw):
        return None
    parsed = parse_opened_at(raw)
    if parsed is None:
        return None
    return parsed.astimezone(timezone.utc).hour


def _entry_hour_utc(trade: JournalTrade, match: FeeMatch) -> int | None:
    opening_times = []
    for fill in match.fills:
        if fill.open_close == "OPEN" and fill.executed_at and ("T" in fill.executed_at or ":" in fill.executed_at):
            parsed = parse_opened_at(fill.executed_at)
            if parsed is not None:
                opening_times.append(parsed.astimezone(timezone.utc))
    if opening_times:
        return min(opening_times).hour
    return _parse_utc_hour(trade.opened_at)


def _directional_bias(trade: JournalTrade, legs: list[dict] | None = None) -> str:
    strategy = (trade.strategy_type or "").strip().lower().replace("_", "-")
    if strategy in BULLISH_STRATEGIES:
        return "bullish"
    if strategy in BEARISH_STRATEGIES:
        return "bearish"
    if strategy in NEUTRAL_STRATEGIES:
        return "neutral"

    parsed_legs = legs if legs is not None else parse_legs(trade.legs_json)
    valid = []
    for leg in parsed_legs:
        opt_type = str(leg.get("option_type") or "").strip().lower()
        expiration = str(leg.get("expiration") or "").strip()
        try:
            qty = float(leg.get("quantity", 0))
            strike = float(leg.get("strike", 0))
        except (TypeError, ValueError):
            continue
        if opt_type in {"call", "put"} and qty != 0 and isfinite(qty) and isfinite(strike):
            valid.append((opt_type, qty, strike, expiration))

    if not valid:
        return "unknown"

    # Two-leg spread on same option type with opposite quantities
    if len(valid) == 2 and valid[0][0] == valid[1][0] and valid[0][1] * valid[1][1] < 0:
        opt_type = valid[0][0]
        exp_a, exp_b = valid[0][3], valid[1][3]
        if exp_a and exp_b and exp_a != exp_b:
            return "neutral"
        if valid[0][2] != valid[1][2] and abs(valid[0][1]) == abs(valid[1][1]):
            low_leg, high_leg = sorted(valid, key=lambda item: item[2])
            if opt_type == "call":
                return "bullish" if low_leg[1] > 0 else "bearish"
            return "bullish" if high_leg[1] < 0 else "bearish"
        return "neutral"

    signs = []
    for opt_type, qty, _, _ in valid:
        sign = 1 if (opt_type == "call" and qty > 0) or (opt_type == "put" and qty < 0) else -1
        signs.append(sign)

    if all(s > 0 for s in signs):
        return "bullish"
    if all(s < 0 for s in signs):
        return "bearish"
    return "neutral"


def trade_facts(
    trade: JournalTrade,
    match: FeeMatch,
    event_count: int,
    vix: VixContext,
    *,
    events: list[TradeEvent] | None = None,
    legs: list[dict] | None = None,
) -> dict:
    gross_pnl = trade.realised_pnl
    risk = trade.max_risk
    if risk is not None and (not isfinite(risk) or risk <= 0 or other_trade_has_undefined_risk(trade)):
        risk = None
    r_multiple = gross_pnl / risk if gross_pnl is not None and risk is not None else None
    opened = journal_date(trade.opened_at)
    expiration = journal_expiration_date(trade)
    dte = trade.dte_at_entry
    if dte is None and opened and expiration and expiration >= opened:
        dte = (expiration - opened).days
    hold = holding_days(trade)
    dte_at_close = dte_remaining_at_close(trade)
    max_profit = _finite_number(trade.max_profit)
    if max_profit is not None and max_profit <= 0:
        max_profit = None
    capture = _finite_number(premium_capture(trade))
    pnl_pct_of_max = _finite_number(trade.pnl_pct_of_max)
    if pnl_pct_of_max is None and gross_pnl is not None and max_profit is not None:
        pnl_pct_of_max = gross_pnl / max_profit
    pnl_per_day = (
        round(gross_pnl / max(hold, 1), 2)
        if gross_pnl is not None and hold is not None
        else None
    )
    tags = re.findall(r"\[[^\]]+\]|[^\s,]+", trade.tags)
    roll_events = [event for event in (events or []) if _is_roll_or_adjust_event(event)]
    roll_count = len(roll_events)
    roll_pnls = [
        float(event.realised_pnl)
        for event in roll_events
        if event.realised_pnl is not None and isfinite(event.realised_pnl)
    ]
    adjustment_pnl = round(sum(roll_pnls), 2) if roll_pnls else None
    adjustment_pnl_known_count = len(roll_pnls)
    has_roll_tag = any(tag.strip("[]").upper() in ROLL_ADJUST_TAGS for tag in tags)
    confirmed_rolled_defined_risk = (
        not is_marker_excluded(trade)
        and not _is_tentative_adjustment_note(trade.notes)
        and is_rolled_defined_risk(trade)
    )
    is_rolled = (
        roll_count > 0
        or has_roll_tag
        or trade.status == "ADJUSTED"
        or confirmed_rolled_defined_risk
    )
    entry_hour = _entry_hour_utc(trade, match)
    bias = _directional_bias(trade, legs)
    context = vix.for_trade(trade)
    return {
        "trade_id": trade.trade_id,
        "symbol": trade.symbol,
        "strategy_type": trade.strategy_type,
        "status": trade.status,
        "opening_side": trade.opening_side or "UNKNOWN",
        "opened_at": trade.opened_at,
        "closed_at": trade.closed_at,
        "expiration": trade.expiration,
        "quantity": trade.quantity,
        "dte_at_entry": dte,
        "dte_at_close": dte_at_close,
        "hold_days": hold,
        "entry_credit": _finite_number(trade.entry_credit),
        "entry_debit": _finite_number(trade.entry_debit),
        "max_profit": max_profit,
        "premium_capture": capture,
        "pnl_pct_of_max": pnl_pct_of_max,
        "pnl_per_day": pnl_per_day,
        "gross_pnl": gross_pnl,
        "fees": match.fees,
        "realised_pnl_source": trade.realised_pnl_source,
        "fee_match_status": match.status,
        "after_cost_pnl": round(gross_pnl - match.fees["total"], 2)
        if gross_pnl is not None and match.fees is not None else None,
        "max_risk": risk,
        "r_multiple": r_multiple,
        "return_on_risk_pct": r_multiple * 100 if r_multiple is not None else None,
        "tags": tags,
        "event_count": event_count,
        "is_rolled": is_rolled,
        "roll_count": roll_count,
        "adjustment_pnl": adjustment_pnl,
        "adjustment_pnl_known_count": adjustment_pnl_known_count,
        "entry_hour_utc": entry_hour,
        "directional_bias": bias,
        **context,
        "coverage": {
            "known_pnl": gross_pnl is not None,
            "fees_matched": match.status == "verified",
            "max_risk": risk is not None,
            "entry_vix": context["entry_vix_prior_close"] is not None,
            "hold_vix": context["hold_vix_observations"] > 0,
        },
    }


def trade_detail(
    trade: JournalTrade,
    facts: dict,
    legs: list[dict],
    events: list[TradeEvent],
    match: FeeMatch,
    marks: list[TradeMark],
) -> dict:
    return {
        **facts,
        "ivr_entry": _finite_number(trade.ivr_entry),
        "underlying_price_entry": _finite_number(trade.underlying_price_entry),
        "underlying_price_exit": _finite_number(trade.underlying_price_exit),
        "marks": [asdict(mark) for mark in marks],
        "excursion": db.trade_mark_excursion(marks),
        "legs": legs,
        "events": [
            {
                **asdict(event),
                "legs_closed": parse_legs(event.legs_closed),
                "legs_opened": parse_legs(event.legs_opened),
            }
            for event in events
        ],
        "matched_fills": [
            {
                "fill_id": fill.fill_id,
                "order_id": fill.order_id,
                "executed_at": fill.executed_at,
                "symbol": fill.symbol,
                "action": fill.action,
                "quantity": fill.quantity,
                "price": fill.price,
                "fees": {field: getattr(fill, field) for field in FEE_FIELDS},
            }
            for fill in match.fills
        ],
        "notes": trade.notes,
        "pnl_derivation": {
            "gross_source": "journal.realised_pnl",
            "journal_source": trade.realised_pnl_source,
            "opening_cashflow": trade.net_opening_cashflow,
            "closing_cashflow": trade.net_closing_cashflow,
            "after_cost_formula": "gross_pnl - fees.total" if match.fees is not None else None,
        },
    }


def _coverage(facts: list[dict]) -> dict:
    closed = [fact for fact in facts if fact["status"] in TERMINAL_STATUSES]
    eligible = {
        "known_pnl": closed,
        "fees_matched": [fact for fact in closed if fact["coverage"]["known_pnl"]],
        "max_risk": facts,
        "entry_vix": facts,
        "hold_vix": facts,
    }
    return {
        key: {"covered": sum(fact["coverage"][key] for fact in rows), "eligible": len(rows)}
        for key, rows in eligible.items()
    }


def other_trades_api_payload(
    db_path: Path,
    account: str | None,
    resource: str,
    trade_id: str | None = None,
    *,
    vix_history_path: Path | None = None,
    today: date | None = None,
) -> dict | None:
    """Read a consistent journal snapshot without invoking schema migrations."""
    if not db_path.is_file():
        if resource == "trade":
            return None
        if resource == "facts":
            return {"trades": []}
        return {"snapshots": [], "coverage": _coverage([]), "balance_scope": "unavailable"}

    with closing(sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        trades = [db.row_to_trade(row) for row in conn.execute("SELECT * FROM trades")] if "trades" in tables else []
        rows = other_trades_rows(trades, account)
        balance_account = dashboard_account_for_rows(rows, account)
        if resource == "trade":
            rows = [trade for trade in rows if trade.trade_id == trade_id]
            if not rows:
                return None

        marks = db.read_trade_marks(conn, rows[0].trade_id) if resource == "trade" and "trade_marks" in tables else []
        timeline = []
        event_counts = {}
        events_by_trade: dict[str, list[TradeEvent]] = defaultdict(list)
        if "trade_events" in tables and resource == "trade":
            timeline = [
                db.row_to_event(row) for row in conn.execute(
                    "SELECT * FROM trade_events WHERE trade_id = ? ORDER BY event_id", (trade_id,),
                )
            ]
            event_counts[trade_id] = len(timeline)
            events_by_trade[trade_id] = timeline
        elif "trade_events" in tables and resource == "facts":
            for row in conn.execute("SELECT * FROM trade_events ORDER BY event_id"):
                ev = db.row_to_event(row)
                events_by_trade[ev.trade_id].append(ev)
            event_counts = {tid: len(ev_list) for tid, ev_list in events_by_trade.items()}

        fills = []
        if rows and "normalized_history_fills" in tables:
            query = "SELECT * FROM normalized_history_fills WHERE order_id IS NOT NULL"
            if account:
                records = conn.execute(query + " AND source_account = ?", (account,))
            else:
                records = conn.execute(query)
            fills = [db.row_to_normalized_history_fill(row) for row in records]
            if "raw_account_transactions" in tables:
                settlements = conn.execute(
                    """SELECT f.*, r.raw_json FROM normalized_history_fills f
                       JOIN raw_account_transactions r USING (raw_id)
                       WHERE f.order_id IS NULL AND f.transaction_type = 'Receive Deliver'
                         AND (? IS NULL OR f.source_account = ?)""", (account, account),
                )
                fills += [
                    fill for row in settlements
                    if (fill := settlement_fill(db.row_to_normalized_history_fill(row), row["raw_json"]))
                ]
            # The broker can revise a transaction after it was first stored. Use its latest version.
            latest = {(fill.source_account, fill.external_id or fill.raw_id): fill
                      for fill in sorted(fills, key=lambda fill: fill.raw_id)}
            fills = list(latest.values())

        evidence = csv_evidence.evidence_rows(conn) if rows and "csv_trade_evidence" in tables else {}
        snapshots = []
        if resource == "account" and balance_account and "account_balance_snapshots" in tables:
            snapshots = [
                dict(row) for row in conn.execute(
                    """SELECT snapshot_date, net_liquidating_value, captured_at
                       FROM account_balance_snapshots WHERE source_account = ? ORDER BY snapshot_date""",
                    (balance_account,),
                )
            ]

    legs = {trade.trade_id: parse_legs(trade.legs_json) for trade in rows}
    matches = match_trade_fees(rows, legs, fills, claimants=trades)
    for trade in rows:
        if trade.trade_id in evidence:
            matches[trade.trade_id] = csv_fee_match(trade, evidence[trade.trade_id])
    vix = VixContext(load_vix_history(vix_history_path or default_vix_history_path()), today or date.today())
    facts = [
        trade_facts(
            trade,
            matches.get(trade.trade_id, FeeMatch()),
            event_counts.get(trade.trade_id, 0),
            vix,
            events=events_by_trade.get(trade.trade_id, []),
            legs=legs[trade.trade_id],
        )
        for trade in rows
    ]
    if resource == "trade":
        trade = rows[0]
        def timeline_key(event: TradeEvent) -> tuple:
            timestamp = parse_opened_at(event.timestamp or "")
            return timestamp is None, timestamp

        timeline.sort(key=timeline_key)
        return trade_detail(trade, facts[0], legs[trade.trade_id], timeline, matches.get(trade.trade_id, FeeMatch()), marks)
    if resource == "facts":
        return {"trades": facts}
    return {
        "snapshots": snapshots,
        "coverage": _coverage(facts),
        "balance_scope": "single_account" if balance_account else "unavailable",
    }
