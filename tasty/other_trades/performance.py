from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
import html
import math
import os
from pathlib import Path
from statistics import mean, median

from journal.models import AccountBalanceSnapshot, JournalTrade
from journal.stats import (
    HOLDING_BUCKETS,
    LOSS_RISK_BUCKETS,
    PerformanceBlock,
    close_date,
    close_order_key,
    dte_bucket,
    dte_remaining_at_close,
    entry_weekday,
    group_performance_by,
    has_unknown_adjustment_pnl,
    holding_bucket,
    is_marker_excluded,
    is_rolled_defined_risk,
    loss_risk_bucket,
    loss_risk_ratio,
    performance_block,
    realized_trades,
)
from tasty.other_trades.calendar import shift_dashboard_month
from tasty.other_trades.rows import journal_date
from tasty.vix import (
    VIX_CHANGE_LABELS,
    VIX_CHANGE_ORDER,
    VIX_REGIME_LABELS,
    VIX_REGIME_ORDER,
    VixBar,
    load_vix_history,
    vix_change_bucket,
    vix_close_on_or_near,
    vix_regime,
    vix_series_for_range,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

OTHER_PERFORMANCE_DTE_ORDER = ("0DTE", "1-7", "8-30", "31+", "UNKNOWN")
OTHER_PERFORMANCE_WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
OTHER_PERFORMANCE_GROUP_LABELS = {
    "0DTE": "0 DTE", "1-7": "1–7 DTE", "8-30": "8–30 DTE", "31+": "31+ DTE", "UNKNOWN": "Unknown",
    "0-1d": "0–1 days", "2-7d": "2–7 days", "8-21d": "8–21 days", "22-45d": "22–45 days", "45d+": "45+ days",
    "OTHER": "Other (small samples)",
    **VIX_REGIME_LABELS,
    **VIX_CHANGE_LABELS,
}
# Groups smaller than this are too noisy to call an edge or a leak.
OTHER_PERFORMANCE_INSIGHT_MIN_TRADES = 10
OTHER_PERFORMANCE_COMPACT_MIN_TRADES = 5


def default_vix_history_path() -> Path:
    private_data_root = os.environ.get("TOC_PRIVATE_DATA_ROOT")
    if private_data_root:
        root = Path(private_data_root).expanduser()
        if not root.is_absolute():
            root = PROJECT_ROOT / root
        return root / "vix-history.csv"
    return Path("vix-history.csv")


def format_money(value: float | None, unknown: str = "UNKNOWN") -> str:
    if value is None:
        return unknown
    sign = "+" if value >= 0 else "-"
    return f"{sign}${abs(value):,.0f}"


def format_percent(value: float | None) -> str:
    return "UNKNOWN" if value is None else f"{value:.0%}"


def format_dollars(value: float) -> str:
    """Unsigned amount, for sizes such as an average loss or a risk figure."""
    return f"${abs(value):,.0f}"


def format_profit_factor(value: float | None) -> str:
    return "—" if value is None else "∞ (no gross loss)" if math.isinf(value) else f"{value:.2f}"


def other_trade_has_undefined_risk(trade: JournalTrade) -> bool:
    return trade.strategy_type in {"short-call", "short-put", "short-strangle"}


def performance_group_label(key: str, group: str) -> str:
    if group == "vix" and key in VIX_REGIME_LABELS:
        return VIX_REGIME_LABELS[key]
    if group == "vix_change" and key in VIX_CHANGE_LABELS:
        return VIX_CHANGE_LABELS[key]
    if key in OTHER_PERFORMANCE_GROUP_LABELS:
        return OTHER_PERFORMANCE_GROUP_LABELS[key]
    return key.replace("-", " ").capitalize() if group == "strategy" else key


def trade_entry_vix(trade: JournalTrade, vix_history: dict[date, VixBar] | None) -> float | None:
    if not vix_history:
        return None
    return vix_close_on_or_near(vix_history, journal_date(trade.opened_at))


def trade_close_vix(trade: JournalTrade, vix_history: dict[date, VixBar] | None) -> float | None:
    if not vix_history:
        return None
    return vix_close_on_or_near(vix_history, close_date(trade))


def breakeven_win_rate(block: PerformanceBlock) -> float | None:
    if not block.average_winner or not block.average_loser:
        return None
    loss = abs(block.average_loser)
    return loss / (block.average_winner + loss)


def performance_block_payload(block: PerformanceBlock) -> dict[str, object]:
    profit_factor = block.profit_factor
    return {
        "n": block.known_closed,
        "closed": block.total_closed,
        "wins": block.wins,
        "losses": block.losses,
        "net": block.net_pnl,
        "win": block.win_rate,
        "avg": block.average_pnl,
        "aw": block.average_winner,
        "al": block.average_loser,
        "pf": None if profit_factor is None else "inf" if math.isinf(profit_factor) else round(profit_factor, 2),
        "roc": block.return_on_capital,
        "roc_covered": block.capital_covered,
        "dd": block.max_drawdown,
        "streak": block.losing_streak,
        "hold": None if block.average_hold_days is None else round(block.average_hold_days, 1),
        "breakeven": breakeven_win_rate(block),
    }


def performance_loss_severity_payload(trades: list[JournalTrade]) -> dict[str, object]:
    known_losses = [
        trade for trade in realized_trades(trades)
        if trade.realised_pnl is not None and trade.realised_pnl < 0
    ]
    bucket_counts = {label: 0 for label in LOSS_RISK_BUCKETS}
    bucket_nets = {label: 0.0 for label in LOSS_RISK_BUCKETS}
    ratios: list[float] = []
    severe_n = 0
    severe_net = 0.0
    max_n = 0
    max_net = 0.0
    for trade in known_losses:
        ratio = loss_risk_ratio(trade)
        bucket = loss_risk_bucket(trade)
        if ratio is None or bucket is None:
            continue
        pnl = float(trade.realised_pnl)
        ratios.append(ratio)
        bucket_counts[bucket] += 1
        bucket_nets[bucket] += pnl
        if ratio >= 0.70:
            severe_n += 1
            severe_net += pnl
        if ratio >= 0.90:
            max_n += 1
            max_net += pnl
    return {
        "covered": len(ratios),
        "total_losses": len(known_losses),
        "avg_pct": round(mean(ratios), 4) if ratios else None,
        "median_pct": round(median(ratios), 4) if ratios else None,
        "severe_n": severe_n,
        "severe_net": round(severe_net, 2),
        "max_n": max_n,
        "max_net": round(max_net, 2),
        "buckets": [
            {"key": label, "label": label, "n": bucket_counts[label], "net": round(bucket_nets[label], 2)}
            for label in LOSS_RISK_BUCKETS
        ],
    }


def performance_plan_adherence_payload(
    trades: list[JournalTrade], vix_history: dict[date, VixBar] | None = None,
) -> dict[str, object]:
    known = [trade for trade in realized_trades(trades) if trade.realised_pnl is not None]
    dte30 = [trade for trade in known if trade.dte_at_entry is not None and trade.dte_at_entry >= 30]
    closed_ge_21 = [
        trade for trade in dte30
        if (rem := dte_remaining_at_close(trade)) is not None and rem >= 21
    ]
    held_lt_21 = [
        trade for trade in dte30
        if (rem := dte_remaining_at_close(trade)) is not None and rem < 21
    ]
    short_dated = [trade for trade in known if dte_bucket(trade.dte_at_entry) in {"0DTE", "1-7"}]
    swing = [trade for trade in known if dte_bucket(trade.dte_at_entry) in {"8-30", "31+"}]
    rolled = [trade for trade in known if is_rolled_defined_risk(trade)]
    vix_lt_20 = [
        trade for trade in known
        if (ev := trade_entry_vix(trade, vix_history)) is not None and ev < 20.0
    ]
    vix_ge_20 = [
        trade for trade in known
        if (ev := trade_entry_vix(trade, vix_history)) is not None and ev >= 20.0
    ]
    return {
        "dte_21_closed_ge_21": performance_block_payload(performance_block(closed_ge_21)),
        "dte_21_held_lt_21": performance_block_payload(performance_block(held_lt_21)),
        "short_dated": performance_block_payload(performance_block(short_dated)),
        "swing": performance_block_payload(performance_block(swing)),
        "rolled_defined_risk": performance_block_payload(performance_block(rolled)),
        "vix_lt_20": performance_block_payload(performance_block(vix_lt_20)),
        "vix_ge_20": performance_block_payload(performance_block(vix_ge_20)),
    }


def performance_yoy_bridge(base: dict[str, object], curr: dict[str, object]) -> dict[str, object] | None:
    """Exact algebraic decomposition of net P/L change from base period to curr period."""
    n1, n2 = int(base["n"]), int(curr["n"])
    if n1 <= 0 or n2 <= 0:
        return None
    net1, net2 = float(base["net"]), float(curr["net"])
    avg1 = float(base["avg"] or 0.0)
    w1, w2 = int(base["wins"]) / n1, int(curr["wins"]) / n2
    l1, l2 = int(base["losses"]) / n1, int(curr["losses"]) / n2
    aw1, aw2 = float(base["aw"] or 0.0), float(curr["aw"] or 0.0)
    al1, al2 = float(base["al"] or 0.0), float(curr["al"] or 0.0)
    volume = round((n2 - n1) * avg1, 2)
    win_rate = round(n2 * ((w2 - w1) * aw1 + (l2 - l1) * al1), 2)
    avg_win = round(n2 * w2 * (aw2 - aw1), 2)
    avg_loss = round(n2 * l2 * (al2 - al1), 2)
    return {
        "base_net": round(net1, 2),
        "curr_net": round(net2, 2),
        "delta": round(net2 - net1, 2),
        "volume": volume,
        "win_rate": win_rate,
        "avg_win": avg_win,
        "avg_loss": avg_loss,
    }


def performance_group_payload(
    trades: list[JournalTrade], group: str, key: Callable[[JournalTrade], str | None], order: tuple[str, ...] | None = None,
) -> list[dict[str, object]]:
    blocks = {label: block for label, block in group_performance_by(trades, key).items() if block.known_closed}
    labels = [label for label in order if label in blocks] if order else sorted(blocks, key=lambda label: -blocks[label].net_pnl)
    return [{"key": label, "label": performance_group_label(label, group), **performance_block_payload(blocks[label])} for label in labels]


def compact_strategy_payload(trades: list[JournalTrade]) -> list[dict[str, object]]:
    """Strategy chart rows, with rarely traded strategies pooled so the chart stays short."""
    blocks = group_performance_by(trades, lambda trade: trade.strategy_type or "UNKNOWN")
    small = {label for label, block in blocks.items() if 0 < block.known_closed < OTHER_PERFORMANCE_COMPACT_MIN_TRADES}
    pooled = lambda trade: "OTHER" if (trade.strategy_type or "UNKNOWN") in small else (trade.strategy_type or "UNKNOWN")
    return performance_group_payload(trades, "strategy", pooled if len(small) > 1 else lambda trade: trade.strategy_type or "UNKNOWN")


def performance_insights(groups: dict[str, list[dict[str, object]]], summary: PerformanceBlock) -> list[dict[str, str]]:
    """Plain-English call-outs: the biggest leaks and edges among groups with enough trades."""
    group_names = {"strategy": "", "dte": "", "hold": "holding period", "weekday": "entry day", "vix": "entry regime"}
    candidates = [
        (name, row) for name in group_names for row in groups.get(name, [])
        if row["n"] >= OTHER_PERFORMANCE_INSIGHT_MIN_TRADES
    ]
    leaks = sorted(
        (item for item in candidates if item[1]["pf"] not in (None, "inf") and item[1]["pf"] < 1.05),
        key=lambda item: item[1]["net"],
    )[:3]
    edges = sorted(
        (item for item in candidates if item[1]["pf"] == "inf" or (item[1]["pf"] is not None and item[1]["pf"] >= 2)),
        key=lambda item: -item[1]["net"],
    )[:2]
    insights: list[dict[str, str]] = []
    for name, row in leaks:
        verb = "is losing" if row["net"] < 0 else "is only breaking even at"
        insights.append({
            "kind": "leak",
            "subject": f"{row['label']}" + (f" ({group_names[name]})" if group_names[name] else ""),
            "text": f"{verb} {format_money(row['net'])} over {row['n']} trades",
            "detail": f"{format_percent(row['win'])} win rate, but avg loss {format_dollars(row['al'] or 0)} vs avg win "
            f"{format_dollars(row['aw'] or 0)} · profit factor {row['pf']}",
        })
    for name, row in edges:
        insights.append({
            "kind": "edge",
            "subject": f"{row['label']}" + (f" ({group_names[name]})" if group_names[name] else ""),
            "text": f"made {format_money(row['net'])} over {row['n']} trades",
            "detail": f"{format_percent(row['win'])} win · profit factor {format_profit_factor(math.inf if row['pf'] == 'inf' else row['pf'])}"
            f" · {format_percent(row['roc'])} on risk",
        })
    breakeven = breakeven_win_rate(summary)
    if breakeven is not None and summary.win_rate is not None:
        margin = summary.win_rate - breakeven
        verdict = (
            "so the high win rate is what carries the profit." if margin >= 0.05
            else "so there's very little room: a few more losses and this turns negative." if margin >= 0
            else "so the losses outweigh the wins: cut loss size or win more often."
        )
        insights.append({
            "kind": "info",
            "subject": f"{format_percent(summary.win_rate)} win rate",
            "text": f"vs {format_percent(breakeven)} needed to break even",
            "detail": f"Your average loss ({format_dollars(summary.average_loser)}) is "
            f"{abs(summary.average_loser) / summary.average_winner:.1f}× your average win ({format_dollars(summary.average_winner)}), "
            + verdict,
        })
    if not insights:
        insights.append({"kind": "info", "subject": "Not enough trades yet", "text": "", "detail": f"Call-outs need groups with {OTHER_PERFORMANCE_INSIGHT_MIN_TRADES}+ closed trades."})
    return insights


def performance_months_payload(trades: list[JournalTrade], start: date | None, end: date | None) -> list[dict[str, object]]:
    blocks = group_performance_by(trades, lambda trade: close_date(trade).strftime("%Y-%m") if close_date(trade) else None)
    if not blocks and start is None:
        return []
    first = start or date.fromisoformat(min(blocks) + "-01")
    last = end or date.fromisoformat(max(blocks) + "-01")
    months: list[dict[str, object]] = []
    cursor = first.replace(day=1)
    while cursor <= last:
        block = blocks.get(f"{cursor:%Y-%m}")
        months.append({"month": f"{cursor:%Y-%m}", "n": block.known_closed if block else 0, "net": block.net_pnl if block else 0.0,
                       "win": block.win_rate if block else None, "pf": performance_block_payload(block)["pf"] if block else None})
        cursor = shift_dashboard_month(cursor, 1)
    return months


def performance_period_payload(
    trades: list[JournalTrade],
    label: str,
    month_start: date | None,
    month_end: date | None,
    vix_history: dict[date, VixBar] | None = None,
) -> dict[str, object]:
    summary = performance_block(trades)
    known = [trade for trade in realized_trades(trades) if trade.realised_pnl is not None]
    cumulative = 0.0
    equity: list[list[object]] = []
    dated = sorted((trade for trade in known if close_date(trade)), key=close_order_key)
    for trade in dated:
        cumulative += float(trade.realised_pnl)
        entry_v = trade_entry_vix(trade, vix_history)
        close_v = trade_close_vix(trade, vix_history)
        point: list[object] = [
            close_date(trade).isoformat(), round(cumulative, 2), trade.symbol.upper(),
            performance_group_label(trade.strategy_type, "strategy"), round(float(trade.realised_pnl), 2),
        ]
        if vix_history:
            point.extend([
                round(entry_v, 2) if entry_v is not None else None,
                round(close_v, 2) if close_v is not None else None,
            ])
        equity.append(point)
    groups = {
        "strategy": performance_group_payload(trades, "strategy", lambda trade: trade.strategy_type or "UNKNOWN"),
        "symbol": performance_group_payload(trades, "symbol", lambda trade: trade.symbol.upper() or "UNKNOWN"),
        "dte": performance_group_payload(trades, "dte", lambda trade: dte_bucket(trade.dte_at_entry), OTHER_PERFORMANCE_DTE_ORDER),
        "hold": performance_group_payload(trades, "hold", holding_bucket, HOLDING_BUCKETS),
        "weekday": performance_group_payload(trades, "weekday", entry_weekday, OTHER_PERFORMANCE_WEEKDAYS),
        "vix": (
            performance_group_payload(
                trades, "vix", lambda trade: vix_regime(trade_entry_vix(trade, vix_history)), VIX_REGIME_ORDER,
            )
            if vix_history else []
        ),
        "vix_change": (
            performance_group_payload(
                trades,
                "vix_change",
                lambda trade: vix_change_bucket(trade_entry_vix(trade, vix_history), trade_close_vix(trade, vix_history)),
                VIX_CHANGE_ORDER,
            )
            if vix_history else []
        ),
    }
    vix_series = (
        vix_series_for_range(vix_history, close_date(dated[0]), close_date(dated[-1]))
        if vix_history and dated else []
    )
    return {
        "label": label,
        "summary": performance_block_payload(summary),
        "undated": sum(1 for trade in known if close_date(trade) is None),
        "adj_unknown": sum(1 for trade in known if has_unknown_adjustment_pnl(trade)),
        "equity": equity,
        "vix_series": vix_series,
        "months": performance_months_payload(trades, month_start, month_end),
        "pnls": [round(float(trade.realised_pnl), 2) for trade in known],
        "groups": groups,
        "strategy_compact": compact_strategy_payload(trades),
        "insights": performance_insights(groups, summary),
        "loss_severity": performance_loss_severity_payload(trades),
        "plan_adherence": performance_plan_adherence_payload(trades, vix_history),
    }


PERFORMANCE_FILTER_KEYS: dict[str, Callable[[JournalTrade], str]] = {
    "strategy": lambda trade: trade.strategy_type or "UNKNOWN",
    "symbol": lambda trade: trade.symbol.upper(),
    "dte": lambda trade: dte_bucket(trade.dte_at_entry),
}
PERFORMANCE_ALL_FILTER_GROUPS = ("strategy", "symbol", "dte", "vix")


def normalize_performance_filters(filters: dict[str, list[str]] | None) -> dict[str, list[str]]:
    """Clean requested filter keys; raises ValueError for a DTE or VIX bucket that does not exist."""
    normalized: dict[str, list[str]] = {}
    for group in PERFORMANCE_ALL_FILTER_GROUPS:
        values = [value.strip() for value in (filters or {}).get(group, []) if value and value.strip()]
        if group == "symbol":
            values = [value.upper() for value in values]
        unknown_dte = [value for value in values if group == "dte" and value not in OTHER_PERFORMANCE_DTE_ORDER]
        if unknown_dte:
            raise ValueError(f"Unknown DTE filter {unknown_dte[0]!r}; use one of {', '.join(OTHER_PERFORMANCE_DTE_ORDER)}.")
        unknown_vix = [value for value in values if group == "vix" and value not in VIX_REGIME_ORDER]
        if unknown_vix:
            raise ValueError(f"Unknown VIX filter {unknown_vix[0]!r}; use one of {', '.join(VIX_REGIME_ORDER)}.")
        normalized[group] = list(dict.fromkeys(values))
    return normalized


def filter_performance_rows(
    rows: list[JournalTrade],
    strategies: set[str],
    symbols: set[str],
    dtes: set[str],
    vixes: set[str] | None = None,
    vix_history: dict[date, VixBar] | None = None,
) -> list[JournalTrade]:
    """OR within a dimension, AND across them; an empty set leaves that dimension unfiltered."""
    wanted = {"strategy": strategies, "symbol": symbols, "dte": dtes}
    vix_wanted = vixes or set()
    return [
        trade for trade in rows
        if all(not values or PERFORMANCE_FILTER_KEYS[group](trade) in values for group, values in wanted.items())
        and (not vix_wanted or vix_regime(trade_entry_vix(trade, vix_history)) in vix_wanted)
    ]


def performance_filter_options(
    rows: list[JournalTrade], vix_history: dict[date, VixBar] | None = None,
) -> dict[str, list[dict[str, object]]]:
    """Every filter value present in the rows, with its all-time count of closed trades with known P/L."""
    options: dict[str, list[dict[str, object]]] = {}
    for group, key in PERFORMANCE_FILTER_KEYS.items():
        counts = {label: block.known_closed for label, block in group_performance_by(rows, key).items()}
        if group == "dte":
            ordered = [label for label in OTHER_PERFORMANCE_DTE_ORDER if label in counts]
        else:
            ordered = sorted(counts, key=lambda label: (-counts[label], label))
        options[group] = [{"key": label, "label": performance_group_label(label, group), "n": counts[label]} for label in ordered]
    if vix_history:
        vix_counts = {
            label: block.known_closed
            for label, block in group_performance_by(
                rows, lambda trade: vix_regime(trade_entry_vix(trade, vix_history)),
            ).items()
        }
        options["vix"] = [
            {"key": label, "label": performance_group_label(label, "vix"), "n": vix_counts[label]}
            for label in VIX_REGIME_ORDER
            if label in vix_counts
        ]
    else:
        options["vix"] = []
    return options


def other_trades_performance_payload(
    rows: list[JournalTrade],
    today: date,
    filters: dict[str, list[str]] | None = None,
    vix_history: dict[date, VixBar] | None = None,
    *,
    vix_history_path: Path | None = None,
) -> dict[str, object]:
    if vix_history is None:
        vix_history = load_vix_history(vix_history_path or default_vix_history_path())
    active = normalize_performance_filters(filters)
    filter_options = performance_filter_options(rows, vix_history)
    # Keep year buttons stable across filter selections by discovering years from unfiltered rows.
    closed_years = sorted(
        {
            day.year
            for trade in realized_trades(rows)
            if trade.realised_pnl is not None and (day := close_date(trade)) is not None
        },
        reverse=True,
    )
    rows = filter_performance_rows(
        rows, set(active["strategy"]), set(active["symbol"]), set(active["dte"]), set(active["vix"]), vix_history,
    )
    closed_on = lambda trade: close_date(trade)
    year_rows = [trade for trade in rows if (day := closed_on(trade)) and day.year == today.year]
    recent_start = today - timedelta(days=90)
    recent_rows = [trade for trade in rows if (day := closed_on(trade)) and recent_start <= day <= today]
    open_rows = [trade for trade in rows if trade.status in {"OPEN", "ADJUSTED", "REVIEW"} and not is_marker_excluded(trade)]
    periods: dict[str, dict[str, object]] = {
        "all": performance_period_payload(rows, "All time", None, None, vix_history),
        "ytd": performance_period_payload(year_rows, f"{today.year} YTD", date(today.year, 1, 1), today.replace(day=1), vix_history),
    }
    year_periods: list[dict[str, object]] = []
    if today.year in closed_years or not closed_years:
        year_periods.append({"year": today.year, "key": "ytd", "label": f"{today.year} YTD"})
    for yr in closed_years:
        if yr == today.year:
            continue
        key = f"y{yr}"
        yr_rows = [trade for trade in rows if (day := closed_on(trade)) and day.year == yr]
        periods[key] = performance_period_payload(yr_rows, str(yr), date(yr, 1, 1), date(yr, 12, 1), vix_history)
        year_periods.append({"year": yr, "key": key, "label": str(yr)})
    periods["last90"] = performance_period_payload(recent_rows, "Last 90 days", recent_start.replace(day=1), today.replace(day=1), vix_history)
    return {
        "as_of": today.isoformat(),
        "vix_available": bool(vix_history),
        "periods": periods,
        "year_periods": year_periods,
        "open": [
            {
                "symbol": trade.symbol.upper(),
                "strategy": performance_group_label(trade.strategy_type, "strategy"),
                "expiration": trade.expiration,
                "risk": trade.max_risk,
                "risk_text": format_dollars(trade.max_risk) if trade.max_risk is not None
                else "Undefined" if other_trade_has_undefined_risk(trade) else "Unknown",
            }
            for trade in sorted(open_rows, key=lambda trade: trade.expiration)
        ],
        "filters": active,
        "filter_options": filter_options,
    }


def _report_pf_text(value: object) -> str:
    if value is None:
        return "—"
    if value == "inf":
        return "∞"
    return f"{float(value):.2f}"


def _report_pct_text(value: object) -> str:
    return "—" if value is None else f"{float(value) * 100:.1f}%"


def _report_money_text(value: object) -> str:
    return "—" if value is None else format_money(float(value))


def _report_plain_dollars(value: object) -> str:
    return "—" if value is None else format_dollars(float(value))


def _resolve_report_yoy_pair(
    payload: dict[str, object], from_year: str | None, to_year: str | None,
) -> tuple[dict[str, object], dict[str, object]] | None:
    year_periods = payload.get("year_periods") or []
    if len(year_periods) < 2:
        return None
    by_year = {str(item["year"]): item for item in year_periods}
    by_key = {str(item["key"]): item for item in year_periods}
    curr = by_year.get(str(to_year or "")) or by_key.get(str(to_year or "")) or year_periods[0]
    base = by_year.get(str(from_year or "")) or by_key.get(str(from_year or "")) or next(
        (item for item in year_periods if item["key"] != curr["key"]), year_periods[1],
    )
    if base["key"] == curr["key"]:
        base = next((item for item in year_periods if item["key"] != curr["key"]), None)
        if base is None:
            return None
    return base, curr


def build_other_trades_performance_report(
    payload: dict[str, object],
    snapshot: AccountBalanceSnapshot | None = None,
    period_key: str = "all",
    from_year: str | None = None,
    to_year: str | None = None,
    generated_at: str | None = None,
) -> dict[str, str]:
    """Build standalone HTML and Markdown performance reports from a performance payload."""
    periods = payload["periods"]
    selected_key = period_key if period_key in periods else "all"
    period = periods[selected_key]
    summary = period["summary"]
    as_of = str(payload.get("as_of") or date.today().isoformat())
    stamp = generated_at or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    filters = payload.get("filters") or {}
    filter_parts = [
        f"{dim.title()}: {', '.join(values)}"
        for dim in ("strategy", "symbol", "dte", "vix")
        if (values := filters.get(dim))
    ]
    filter_text = " · ".join(filter_parts) if filter_parts else "None (all trades)"

    pair = _resolve_report_yoy_pair(payload, from_year, to_year)
    yoy_bridge = None
    yoy_base = yoy_curr = None
    yoy_base_meta = yoy_curr_meta = None
    if pair is not None:
        yoy_base_meta, yoy_curr_meta = pair
        yoy_base = periods[yoy_base_meta["key"]]
        yoy_curr = periods[yoy_curr_meta["key"]]
        yoy_bridge = performance_yoy_bridge(yoy_base["summary"], yoy_curr["summary"])

    # --- Markdown report ---
    md: list[str] = [
        f"# All Other Trades — Performance Report ({period['label']})",
        "",
        f"- **Generated:** {stamp}",
        f"- **Period:** {period['label']}",
        f"- **Active filters:** {filter_text}",
    ]
    if snapshot is not None:
        md.append(f"- **Latest verified NLV:** ${snapshot.net_liquidating_value:,.2f} (captured {snapshot.captured_at})")
    md.extend([
        "",
        f"## 1. Summary — {period['label']}",
        "",
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Net P/L | {_report_money_text(summary['net'])} |",
        f"| Closed Trades (known P/L) | {summary['n']} / {summary['closed']} |",
        f"| Win Rate | {_report_pct_text(summary['win'])} |",
        f"| Break-Even Win Rate | {_report_pct_text(summary['breakeven'])} |",
        f"| Avg Win / Avg Loss | {_report_plain_dollars(summary['aw'])} / {_report_plain_dollars(summary['al'])} |",
        f"| Expectancy / Trade | {_report_money_text(summary['avg'])} |",
        f"| Profit Factor | {_report_pf_text(summary['pf'])} |",
        f"| Return on Risk | {_report_pct_text(summary['roc'])} |",
        f"| Max Drawdown | {_report_money_text(summary['dd'])} |",
        f"| Max Losing Streak | {summary['streak']} |",
        f"| Avg Hold Days | {summary['hold'] if summary['hold'] is not None else '—'} |",
    ])

    if yoy_base is not None and yoy_curr is not None and yoy_base_meta and yoy_curr_meta:
        bs, cs = yoy_base["summary"], yoy_curr["summary"]
        bl, cl = yoy_base["loss_severity"], yoy_curr["loss_severity"]
        bp, cp = yoy_base["plan_adherence"], yoy_curr["plan_adherence"]
        b_margin = (bs["win"] - bs["breakeven"]) if bs["win"] is not None and bs["breakeven"] is not None else None
        c_margin = (cs["win"] - cs["breakeven"]) if cs["win"] is not None and cs["breakeven"] is not None else None
        md.extend([
            "",
            f"## 2. Year-over-Year Comparison ({yoy_curr_meta['label']} vs {yoy_base_meta['label']})",
            "",
            f"| Metric | {yoy_base_meta['label']} | {yoy_curr_meta['label']} |",
            "| --- | ---: | ---: |",
            f"| Net P/L | {_report_money_text(bs['net'])} | {_report_money_text(cs['net'])} |",
            f"| Closed Trades | {bs['n']} | {cs['n']} |",
            f"| Win Rate | {_report_pct_text(bs['win'])} | {_report_pct_text(cs['win'])} |",
            f"| Break-Even Margin | {f'{b_margin * 100:+.1f}pp' if b_margin is not None else '—'} | {f'{c_margin * 100:+.1f}pp' if c_margin is not None else '—'} |",
            f"| Avg Win / Avg Loss | {_report_plain_dollars(bs['aw'])} / {_report_plain_dollars(bs['al'])} | {_report_plain_dollars(cs['aw'])} / {_report_plain_dollars(cs['al'])} |",
            f"| Profit Factor | {_report_pf_text(bs['pf'])} | {_report_pf_text(cs['pf'])} |",
            f"| Max Drawdown | {_report_money_text(bs['dd'])} | {_report_money_text(cs['dd'])} |",
            f"| Losses ≥70% Max Risk | {bl['severe_n']} ({_report_money_text(bl['severe_net'])}) | {cl['severe_n']} ({_report_money_text(cl['severe_net'])}) |",
            f"| Losses ≥90% Max Risk | {bl['max_n']} ({_report_money_text(bl['max_net'])}) | {cl['max_n']} ({_report_money_text(cl['max_net'])}) |",
        ])
        if yoy_bridge is not None:
            md.extend([
                "",
                "### P&L Bridge Decomposition",
                "",
                "| Driver | Impact |",
                "| --- | ---: |",
                f"| {yoy_base_meta['label']} Net P/L | {_report_money_text(yoy_bridge['base_net'])} |",
                f"| Trade Volume ({bs['n']} → {cs['n']}) | {_report_money_text(yoy_bridge['volume'])} |",
                f"| Win Rate ({_report_pct_text(bs['win'])} → {_report_pct_text(cs['win'])}) | {_report_money_text(yoy_bridge['win_rate'])} |",
                f"| Avg Win Size ({_report_plain_dollars(bs['aw'])} → {_report_plain_dollars(cs['aw'])}) | {_report_money_text(yoy_bridge['avg_win'])} |",
                f"| Avg Loss Size ({_report_plain_dollars(bs['al'])} → {_report_plain_dollars(cs['al'])}) | {_report_money_text(yoy_bridge['avg_loss'])} |",
                f"| **{yoy_curr_meta['label']} Net P/L** | **{_report_money_text(yoy_bridge['curr_net'])}** |",
            ])
        md.extend([
            "",
            "### Trade-Plan Adherence",
            "",
            f"| Checkpoint | {yoy_base_meta['label']} | {yoy_curr_meta['label']} |",
            "| --- | ---: | ---: |",
            f"| 30+ DTE closed ≥21 DTE left | {bp['dte_21_closed_ge_21']['n']} trades · {_report_money_text(bp['dte_21_closed_ge_21']['net'])} ({_report_pct_text(bp['dte_21_closed_ge_21']['win'])}) | {cp['dte_21_closed_ge_21']['n']} trades · {_report_money_text(cp['dte_21_closed_ge_21']['net'])} ({_report_pct_text(cp['dte_21_closed_ge_21']['win'])}) |",
            f"| 30+ DTE held <21 DTE left | {bp['dte_21_held_lt_21']['n']} trades · {_report_money_text(bp['dte_21_held_lt_21']['net'])} ({_report_pct_text(bp['dte_21_held_lt_21']['win'])}) | {cp['dte_21_held_lt_21']['n']} trades · {_report_money_text(cp['dte_21_held_lt_21']['net'])} ({_report_pct_text(cp['dte_21_held_lt_21']['win'])}) |",
            f"| Short-dated (≤7 DTE) | {bp['short_dated']['n']} trades · {_report_money_text(bp['short_dated']['net'])} ({_report_pct_text(bp['short_dated']['win'])}) | {cp['short_dated']['n']} trades · {_report_money_text(cp['short_dated']['net'])} ({_report_pct_text(cp['short_dated']['win'])}) |",
            f"| Swing (8+ DTE) | {bp['swing']['n']} trades · {_report_money_text(bp['swing']['net'])} ({_report_pct_text(bp['swing']['win'])}) | {cp['swing']['n']} trades · {_report_money_text(cp['swing']['net'])} ({_report_pct_text(cp['swing']['win'])}) |",
            f"| Rolled defined-risk lifecycles | {bp['rolled_defined_risk']['n']} trades · {_report_money_text(bp['rolled_defined_risk']['net'])} ({_report_pct_text(bp['rolled_defined_risk']['win'])}) | {cp['rolled_defined_risk']['n']} trades · {_report_money_text(cp['rolled_defined_risk']['net'])} ({_report_pct_text(cp['rolled_defined_risk']['win'])}) |",
        ])
        if payload.get("vix_available"):
            md.extend([
                f"| Entry VIX < 20 (calm/normal) | {bp['vix_lt_20']['n']} trades · {_report_money_text(bp['vix_lt_20']['net'])} ({_report_pct_text(bp['vix_lt_20']['win'])}) | {cp['vix_lt_20']['n']} trades · {_report_money_text(cp['vix_lt_20']['net'])} ({_report_pct_text(cp['vix_lt_20']['win'])}) |",
                f"| Entry VIX ≥ 20 (elevated+) | {bp['vix_ge_20']['n']} trades · {_report_money_text(bp['vix_ge_20']['net'])} ({_report_pct_text(bp['vix_ge_20']['win'])}) | {cp['vix_ge_20']['n']} trades · {_report_money_text(cp['vix_ge_20']['net'])} ({_report_pct_text(cp['vix_ge_20']['win'])}) |",
            ])

    # Insights
    insights = period.get("insights") or []
    if insights:
        md.extend(["", f"## Key Call-outs ({period['label']})", ""])
        for item in insights:
            md.append(f"- **{item['subject']}** {item['text']} — {item['detail']}")

    # Strategy scorecard
    strategies = period["groups"]["strategy"]
    if strategies:
        md.extend([
            "",
            f"## Strategy Scorecard ({period['label']})",
            "",
            "| Strategy | Trades | Net P/L | Win % | Avg Win | Avg Loss | PF | ROC |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for row in strategies:
            md.append(
                f"| {row['label']} | {row['n']} | {_report_money_text(row['net'])} | {_report_pct_text(row['win'])} | "
                f"{_report_plain_dollars(row['aw'])} | {_report_plain_dollars(row['al'])} | {_report_pf_text(row['pf'])} | {_report_pct_text(row['roc'])} |"
            )

    # DTE, Hold, and Entry VIX
    for title_label, grp_key in (("By DTE at Entry", "dte"), ("By Holding Period", "hold"), ("By Entry VIX Regime", "vix"), ("By VIX Change During Hold", "vix_change")):
        grp_rows = period["groups"].get(grp_key) or []
        if grp_rows:
            md.extend([
                "",
                f"## {title_label} ({period['label']})",
                "",
                "| Bucket | Trades | Net P/L | Win % | PF |",
                "| --- | ---: | ---: | ---: | ---: |",
            ])
            for row in grp_rows:
                md.append(f"| {row['label']} | {row['n']} | {_report_money_text(row['net'])} | {_report_pct_text(row['win'])} | {_report_pf_text(row['pf'])} |")

    # Monthly table
    months_with_trades = [m for m in period["months"] if m["n"]]
    if months_with_trades:
        md.extend([
            "",
            f"## Monthly Breakdown ({period['label']})",
            "",
            "| Month | Trades | Net P/L | Win % | PF |",
            "| --- | ---: | ---: | ---: | ---: |",
        ])
        for m in months_with_trades:
            md.append(f"| {m['month']} | {m['n']} | {_report_money_text(m['net'])} | {_report_pct_text(m['win'])} | {_report_pf_text(m['pf'])} |")

    # Symbols (top 5 & bottom 5)
    symbols = period["groups"]["symbol"]
    if symbols:
        best_syms = [r for r in symbols if r["net"] > 0][:5]
        worst_syms = [r for r in reversed(symbols) if r["net"] < 0][:5]
        md.extend(["", f"## Top & Bottom Symbols ({period['label']})", ""])
        if best_syms:
            md.append("**Best:** " + ", ".join(f"{r['label']} ({_report_money_text(r['net'])}, {r['n']} trades)" for r in best_syms))
        if worst_syms:
            md.append("**Worst:** " + ", ".join(f"{r['label']} ({_report_money_text(r['net'])}, {r['n']} trades)" for r in worst_syms))

    # Open exposure
    open_rows = payload.get("open") or []
    if open_rows:
        known_risk = sum(float(r["risk"]) for r in open_rows if r["risk"] is not None)
        md.extend([
            "",
            "## Open Exposure Now",
            "",
            f"- **Open lifecycles:** {len(open_rows)} · **Total known max risk:** {format_dollars(known_risk)}",
        ])
        for row in open_rows:
            md.append(f"  - {row['symbol']} {row['strategy']} (exp {row['expiration']}): {row['risk_text']}")

    markdown = "\n".join(md) + "\n"

    # --- Standalone printable HTML report ---
    def _cls(val: object) -> str:
        if val is None:
            return ""
        v = float(val)
        return "profit" if v > 0 else "loss" if v < 0 else ""

    yoy_html = ""
    if yoy_base is not None and yoy_curr is not None and yoy_base_meta and yoy_curr_meta:
        bs, cs = yoy_base["summary"], yoy_curr["summary"]
        bl, cl = yoy_base["loss_severity"], yoy_curr["loss_severity"]
        bp, cp = yoy_base["plan_adherence"], yoy_curr["plan_adherence"]
        bridge_rows = ""
        if yoy_bridge is not None:
            for lbl, val in (
                (f"{yoy_base_meta['label']} Net P/L", yoy_bridge["base_net"]),
                (f"Volume ({bs['n']} → {cs['n']} trades)", yoy_bridge["volume"]),
                (f"Win Rate ({_report_pct_text(bs['win'])} → {_report_pct_text(cs['win'])})", yoy_bridge["win_rate"]),
                (f"Avg Win ({_report_plain_dollars(bs['aw'])} → {_report_plain_dollars(cs['aw'])})", yoy_bridge["avg_win"]),
                (f"Avg Loss ({_report_plain_dollars(bs['al'])} → {_report_plain_dollars(cs['al'])})", yoy_bridge["avg_loss"]),
                (f"{yoy_curr_meta['label']} Net P/L", yoy_bridge["curr_net"]),
            ):
                bridge_rows += f'<tr><td>{html.escape(lbl)}</td><td class="num {_cls(val)}"><strong>{html.escape(_report_money_text(val))}</strong></td></tr>'
        yoy_html = f'''
        <section class="card">
          <h2>Year-over-Year Comparison ({html.escape(str(yoy_curr_meta["label"]))} vs {html.escape(str(yoy_base_meta["label"]))})</h2>
          <div class="two-col">
            <div>
              <h3>Headline Metrics</h3>
              <table>
                <thead><tr><th>Metric</th><th class="num">{html.escape(str(yoy_base_meta["label"]))}</th><th class="num">{html.escape(str(yoy_curr_meta["label"]))}</th></tr></thead>
                <tbody>
                  <tr><td>Net P/L</td><td class="num {_cls(bs['net'])}"><strong>{html.escape(_report_money_text(bs['net']))}</strong></td><td class="num {_cls(cs['net'])}"><strong>{html.escape(_report_money_text(cs['net']))}</strong></td></tr>
                  <tr><td>Closed Trades</td><td class="num">{bs['n']}</td><td class="num">{cs['n']}</td></tr>
                  <tr><td>Win Rate (Break-Even)</td><td class="num">{html.escape(_report_pct_text(bs['win']))} ({html.escape(_report_pct_text(bs['breakeven']))})</td><td class="num">{html.escape(_report_pct_text(cs['win']))} ({html.escape(_report_pct_text(cs['breakeven']))})</td></tr>
                  <tr><td>Avg Win / Avg Loss</td><td class="num">{html.escape(_report_plain_dollars(bs['aw']))} / {html.escape(_report_plain_dollars(bs['al']))}</td><td class="num">{html.escape(_report_plain_dollars(cs['aw']))} / {html.escape(_report_plain_dollars(cs['al']))}</td></tr>
                  <tr><td>Profit Factor</td><td class="num">{html.escape(_report_pf_text(bs['pf']))}</td><td class="num">{html.escape(_report_pf_text(cs['pf']))}</td></tr>
                  <tr><td>Max Drawdown</td><td class="num loss">{html.escape(_report_money_text(bs['dd']))}</td><td class="num loss">{html.escape(_report_money_text(cs['dd']))}</td></tr>
                  <tr><td>Losses ≥70% Max Risk</td><td class="num">{bl['severe_n']} ({html.escape(_report_money_text(bl['severe_net']))})</td><td class="num loss">{cl['severe_n']} ({html.escape(_report_money_text(cl['severe_net']))})</td></tr>
                  <tr><td>Losses ≥90% Max Risk</td><td class="num">{bl['max_n']} ({html.escape(_report_money_text(bl['max_net']))})</td><td class="num loss">{cl['max_n']} ({html.escape(_report_money_text(cl['max_net']))})</td></tr>
                </tbody>
              </table>
            </div>
            <div>
              <h3>P&amp;L Bridge Decomposition</h3>
              {f'<table><thead><tr><th>Driver</th><th class="num">Impact</th></tr></thead><tbody>{bridge_rows}</tbody></table>' if bridge_rows else '<p class="muted">Need closed trades in both years to decompose the P&amp;L swing.</p>'}
            </div>
          </div>
          <h3>Trade-Plan Adherence</h3>
          <table>
            <thead><tr><th>Checkpoint</th><th class="num">{html.escape(str(yoy_base_meta["label"]))}</th><th class="num">{html.escape(str(yoy_curr_meta["label"]))}</th></tr></thead>
            <tbody>
              <tr><td>30+ DTE closed ≥21 DTE left</td><td class="num {_cls(bp['dte_21_closed_ge_21']['net'])}">{bp['dte_21_closed_ge_21']['n']} trades · {html.escape(_report_money_text(bp['dte_21_closed_ge_21']['net']))} ({html.escape(_report_pct_text(bp['dte_21_closed_ge_21']['win']))})</td><td class="num {_cls(cp['dte_21_closed_ge_21']['net'])}">{cp['dte_21_closed_ge_21']['n']} trades · {html.escape(_report_money_text(cp['dte_21_closed_ge_21']['net']))} ({html.escape(_report_pct_text(cp['dte_21_closed_ge_21']['win']))})</td></tr>
              <tr><td>30+ DTE held &lt;21 DTE left</td><td class="num {_cls(bp['dte_21_held_lt_21']['net'])}">{bp['dte_21_held_lt_21']['n']} trades · {html.escape(_report_money_text(bp['dte_21_held_lt_21']['net']))} ({html.escape(_report_pct_text(bp['dte_21_held_lt_21']['win']))})</td><td class="num {_cls(cp['dte_21_held_lt_21']['net'])}">{cp['dte_21_held_lt_21']['n']} trades · {html.escape(_report_money_text(cp['dte_21_held_lt_21']['net']))} ({html.escape(_report_pct_text(cp['dte_21_held_lt_21']['win']))})</td></tr>
              <tr><td>Short-dated (≤7 DTE)</td><td class="num {_cls(bp['short_dated']['net'])}">{bp['short_dated']['n']} trades · {html.escape(_report_money_text(bp['short_dated']['net']))} ({html.escape(_report_pct_text(bp['short_dated']['win']))})</td><td class="num {_cls(cp['short_dated']['net'])}">{cp['short_dated']['n']} trades · {html.escape(_report_money_text(cp['short_dated']['net']))} ({html.escape(_report_pct_text(cp['short_dated']['win']))})</td></tr>
              <tr><td>Swing (8+ DTE)</td><td class="num {_cls(bp['swing']['net'])}">{bp['swing']['n']} trades · {html.escape(_report_money_text(bp['swing']['net']))} ({html.escape(_report_pct_text(bp['swing']['win']))})</td><td class="num {_cls(cp['swing']['net'])}">{cp['swing']['n']} trades · {html.escape(_report_money_text(cp['swing']['net']))} ({html.escape(_report_pct_text(cp['swing']['win']))})</td></tr>
              <tr><td>Rolled defined-risk lifecycles</td><td class="num {_cls(bp['rolled_defined_risk']['net'])}">{bp['rolled_defined_risk']['n']} trades · {html.escape(_report_money_text(bp['rolled_defined_risk']['net']))} ({html.escape(_report_pct_text(bp['rolled_defined_risk']['win']))})</td><td class="num {_cls(cp['rolled_defined_risk']['net'])}">{cp['rolled_defined_risk']['n']} trades · {html.escape(_report_money_text(cp['rolled_defined_risk']['net']))} ({html.escape(_report_pct_text(cp['rolled_defined_risk']['win']))})</td></tr>
              {f'''<tr><td>Entry VIX &lt; 20 (calm/normal)</td><td class="num {_cls(bp['vix_lt_20']['net'])}">{bp['vix_lt_20']['n']} trades · {html.escape(_report_money_text(bp['vix_lt_20']['net']))} ({html.escape(_report_pct_text(bp['vix_lt_20']['win']))})</td><td class="num {_cls(cp['vix_lt_20']['net'])}">{cp['vix_lt_20']['n']} trades · {html.escape(_report_money_text(cp['vix_lt_20']['net']))} ({html.escape(_report_pct_text(cp['vix_lt_20']['win']))})</td></tr>
              <tr><td>Entry VIX ≥ 20 (elevated+)</td><td class="num {_cls(bp['vix_ge_20']['net'])}">{bp['vix_ge_20']['n']} trades · {html.escape(_report_money_text(bp['vix_ge_20']['net']))} ({html.escape(_report_pct_text(bp['vix_ge_20']['win']))})</td><td class="num {_cls(cp['vix_ge_20']['net'])}">{cp['vix_ge_20']['n']} trades · {html.escape(_report_money_text(cp['vix_ge_20']['net']))} ({html.escape(_report_pct_text(cp['vix_ge_20']['win']))})</td></tr>''' if payload.get("vix_available") else ""}
            </tbody>
          </table>
        </section>'''

    strat_rows_html = "".join(
        f"<tr><td>{html.escape(str(r['label']))}</td><td class='num'>{r['n']}</td><td class='num {_cls(r['net'])}'><strong>{html.escape(_report_money_text(r['net']))}</strong></td>"
        f"<td class='num'>{html.escape(_report_pct_text(r['win']))}</td><td class='num'>{html.escape(_report_plain_dollars(r['aw']))}</td>"
        f"<td class='num'>{html.escape(_report_plain_dollars(r['al']))}</td><td class='num'>{html.escape(_report_pf_text(r['pf']))}</td>"
        f"<td class='num {_cls(r['roc'])}'>{html.escape(_report_pct_text(r['roc']))}</td></tr>"
        for r in strategies
    )
    vix_rows_html = "".join(
        f"<tr><td>{html.escape(str(r['label']))}</td><td class='num'>{r['n']}</td><td class='num {_cls(r['net'])}'><strong>{html.escape(_report_money_text(r['net']))}</strong></td>"
        f"<td class='num'>{html.escape(_report_pct_text(r['win']))}</td><td class='num'>{html.escape(_report_pf_text(r['pf']))}</td></tr>"
        for r in (period["groups"].get("vix") or [])
    )
    month_rows_html = "".join(
        f"<tr><td>{html.escape(str(m['month']))}</td><td class='num'>{m['n']}</td><td class='num {_cls(m['net'])}'><strong>{html.escape(_report_money_text(m['net']))}</strong></td>"
        f"<td class='num'>{html.escape(_report_pct_text(m['win']))}</td><td class='num'>{html.escape(_report_pf_text(m['pf']))}</td></tr>"
        for m in months_with_trades
    )
    insights_html = "".join(
        f"<li class='{html.escape(str(item['kind']))}'><strong>{html.escape(str(item['subject']))}</strong> {html.escape(str(item['text']))}<small>{html.escape(str(item['detail']))}</small></li>"
        for item in insights
    )
    open_html = ""
    if open_rows:
        known_risk = sum(float(r["risk"]) for r in open_rows if r["risk"] is not None)
        open_items = "".join(
            f"<tr><td><strong>{html.escape(str(r['symbol']))}</strong></td><td>{html.escape(str(r['strategy']))}</td><td>{html.escape(str(r['expiration']))}</td><td class='num'>{html.escape(str(r['risk_text']))}</td></tr>"
            for r in open_rows
        )
        open_html = f'''
        <section class="card">
          <h2>Open Exposure Now ({len(open_rows)} trades · {html.escape(format_dollars(known_risk))} known risk)</h2>
          <table><thead><tr><th>Symbol</th><th>Strategy</th><th>Expiration</th><th class="num">Max Risk</th></tr></thead><tbody>{open_items}</tbody></table>
        </section>'''

    snapshot_line = (
        f" · Verified NLV ${snapshot.net_liquidating_value:,.2f} ({html.escape(snapshot.captured_at)})"
        if snapshot is not None else ""
    )
    report_html = f'''<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>All Other Trades Performance Report — {html.escape(str(period["label"]))}</title>
  <style>
    :root {{ --bg:#f6f4ef; --surface:#fff; --ink:#1f2933; --muted:#667085; --line:#d6d3ca; --profit:#0b7a4b; --loss:#b42318; --accent:#2f5d8c; }}
    * {{ box-sizing:border-box }}
    body {{ margin:0; background:var(--bg); color:var(--ink); font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif; font-size:14px; line-height:1.45 }}
    main {{ max-width:980px; margin:0 auto; padding:24px 18px 40px }}
    h1 {{ margin:0 0 4px; font-size:1.45rem }} h2 {{ margin:0 0 10px; font-size:1.05rem }} h3 {{ margin:12px 0 6px; font-size:.82rem; text-transform:uppercase; letter-spacing:.04em; color:var(--muted) }}
    .meta {{ color:var(--muted); font-size:.82rem; margin-bottom:16px }}
    .kpis {{ display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:10px; margin-bottom:14px }}
    .kpi,.card {{ background:var(--surface); border:1px solid var(--line); border-radius:8px; padding:12px 14px }}
    .card {{ margin-bottom:14px }}
    .kpi span {{ display:block; font-size:.74rem; color:var(--muted); font-weight:650 }}
    .kpi strong {{ display:block; font-size:1.3rem; margin-top:2px; font-variant-numeric:tabular-nums }}
    .kpi small {{ display:block; color:var(--muted); font-size:.76rem; margin-top:2px }}
    .profit {{ color:var(--profit) }} .loss {{ color:var(--loss) }} .muted {{ color:var(--muted) }}
    .two-col {{ display:grid; grid-template-columns:1fr 1fr; gap:14px }}
    table {{ width:100%; border-collapse:collapse; font-size:.84rem; font-variant-numeric:tabular-nums }}
    th,td {{ padding:6px 8px; border-top:1px solid #e4e1d8; text-align:left }}
    th {{ background:#ebe7dc; font-size:.72rem; text-transform:uppercase; color:var(--ink); border-top:0 }}
    .num {{ text-align:right }}
    ul.insights {{ list-style:none; margin:0; padding:0; display:grid; gap:8px }}
    ul.insights li {{ padding:8px 10px; border-radius:6px; background:#e8eef5 }}
    ul.insights li.leak {{ background:#fbe9e7 }} ul.insights li.edge {{ background:#e3f3ea }}
    ul.insights small {{ display:block; color:var(--muted); margin-top:2px }}
    @media(max-width:720px) {{ .kpis {{ grid-template-columns:repeat(2,1fr) }} .two-col {{ grid-template-columns:1fr }} }}
    @media print {{ body {{ background:#fff }} main {{ padding:0; max-width:none }} .card,.kpi {{ break-inside:avoid }} }}
  </style>
</head>
<body><main>
  <h1>All Other Trades — Performance Report ({html.escape(str(period["label"]))})</h1>
  <div class="meta">Generated {html.escape(stamp)} · Filters: {html.escape(filter_text)}{snapshot_line}</div>
  <div class="kpis">
    <div class="kpi"><span>Net P/L</span><strong class="{_cls(summary['net'])}">{html.escape(_report_money_text(summary['net']))}</strong><small>{summary['n']} closed · {html.escape(_report_pct_text(summary['roc']))} on risk</small></div>
    <div class="kpi"><span>Win Rate</span><strong>{html.escape(_report_pct_text(summary['win']))}</strong><small>Break-even: {html.escape(_report_pct_text(summary['breakeven']))}</small></div>
    <div class="kpi"><span>Avg Win / Avg Loss</span><strong><span class="profit">{html.escape(_report_plain_dollars(summary['aw']))}</span> / <span class="loss">{html.escape(_report_plain_dollars(summary['al']))}</span></strong><small>Expectancy {html.escape(_report_money_text(summary['avg']))}</small></div>
    <div class="kpi"><span>Profit Factor / Max DD</span><strong>{html.escape(_report_pf_text(summary['pf']))}</strong><small>DD {html.escape(_report_money_text(summary['dd']))} · streak {summary['streak']}</small></div>
  </div>
  {yoy_html}
  {f'<section class="card"><h2>Key Call-outs ({html.escape(str(period["label"]))})</h2><ul class="insights">{insights_html}</ul></section>' if insights_html else ''}
  {f'<section class="card"><h2>Strategy Scorecard ({html.escape(str(period["label"]))})</h2><table><thead><tr><th>Strategy</th><th class="num">Trades</th><th class="num">Net P/L</th><th class="num">Win %</th><th class="num">Avg Win</th><th class="num">Avg Loss</th><th class="num">PF</th><th class="num">ROC</th></tr></thead><tbody>{strat_rows_html}</tbody></table></section>' if strat_rows_html else ''}
  {f'<section class="card"><h2>By Entry VIX Regime ({html.escape(str(period["label"]))})</h2><table><thead><tr><th>VIX Regime</th><th class="num">Trades</th><th class="num">Net P/L</th><th class="num">Win %</th><th class="num">PF</th></tr></thead><tbody>{vix_rows_html}</tbody></table></section>' if vix_rows_html else ''}
  {f'<section class="card"><h2>Monthly Breakdown ({html.escape(str(period["label"]))})</h2><table><thead><tr><th>Month</th><th class="num">Trades</th><th class="num">Net P/L</th><th class="num">Win %</th><th class="num">PF</th></tr></thead><tbody>{month_rows_html}</tbody></table></section>' if month_rows_html else ''}
  {open_html}
</main></body></html>'''

    return {
        "title": f"All Other Trades Performance Report ({period['label']})",
        "period": selected_key,
        "generated_at": stamp,
        "filename_html": f"other-trades-performance-report-{as_of}.html",
        "filename_md": f"other-trades-performance-report-{as_of}.md",
        "html": report_html,
        "markdown": markdown,
    }
