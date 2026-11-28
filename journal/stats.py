from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from statistics import mean

from .models import JournalTrade


@dataclass(frozen=True)
class StatBlock:
    trades: int = 0
    open_trades: int = 0
    adjusted_trades: int = 0
    closed_trades: int = 0
    win_rate: float | None = None
    total_realised_pnl: float = 0.0
    average_pnl: float | None = None
    average_hold_days: float | None = None
    average_premium_capture: float | None = None
    average_return_on_debit: float | None = None
    expectancy: float | None = None
    average_winner: float | None = None
    average_loser: float | None = None
    largest_winner: float | None = None
    largest_loser: float | None = None


@dataclass(frozen=True)
class PerformanceBlock:
    known_closed: int
    total_closed: int
    net_pnl: float
    average_pnl: float | None
    expectancy: float | None
    win_rate: float | None
    average_winner: float | None
    average_loser: float | None
    profit_factor: float | None
    return_on_capital: float | None
    capital_covered: int
    open_lifecycles: int
    known_open_risk: float
    open_risk_covered: int
    max_drawdown: float
    losing_streak: int
    average_hold_days: float | None = None
    wins: int = 0
    losses: int = 0


@dataclass(frozen=True)
class AccountProjection:
    available: bool
    reason: str | None = None
    lookback_months: int = 0
    known_pnl: float = 0.0
    total_closed: int = 0
    known_closed: int = 0
    window_start: date | None = None
    window_end: date | None = None
    monthly_run_rate: float | None = None
    horizon_3: float | None = None
    horizon_6: float | None = None
    horizon_12: float | None = None


# Linked-row markers excluded from open-lifecycle counts to prevent double-counting.
# In-place [ADJUSTMENT-PNL-UNKNOWN] stays on the primary active row and must still count as open.
MARKER_EXCLUSIONS = ("[POSSIBLE-ADJUSTMENT]", "[ADJ-PNL-UNKNOWN]")
UNKNOWN_ADJUSTMENT_PNL_TAGS = ("[ADJ-PNL-UNKNOWN]", "[ADJUSTMENT-PNL-UNKNOWN]")
OPEN_STATUSES = {"OPEN", "ADJUSTED", "REVIEW"}
REALIZED_STATUSES = {"CLOSED", "EXPIRED"}


def dte_bucket(dte: int | None) -> str:
    if dte is None:
        return "UNKNOWN"
    if dte <= 0:
        return "0DTE"
    if dte <= 7:
        return "1-7"
    if dte <= 30:
        return "8-30"
    return "31+"


HOLDING_BUCKETS = ("0-1d", "2-7d", "8-21d", "22-45d", "45d+")
LOSS_RISK_BUCKETS = ("<25%", "25-50%", "50-70%", "70-90%", "90%+")
UNDEFINED_RISK_STRATEGIES = {"short-call", "short-put", "short-strangle"}


def holding_days(trade: JournalTrade) -> int | None:
    opened_on, closed_on = _parse_date(trade.opened_at), close_date(trade)
    if opened_on is None or closed_on is None:
        return None
    return max((closed_on - opened_on).days, 0)


def dte_remaining_at_close(trade: JournalTrade) -> int | None:
    exp_on, closed_on = _parse_date(trade.expiration), close_date(trade)
    if exp_on is None or closed_on is None:
        return None
    return (exp_on - closed_on).days


def loss_risk_ratio(trade: JournalTrade) -> float | None:
    if trade.status not in REALIZED_STATUSES or trade.realised_pnl is None or trade.realised_pnl >= 0:
        return None
    basis = capital_basis(trade)
    if basis is None or basis <= 0:
        return None
    return abs(float(trade.realised_pnl)) / basis


def loss_risk_bucket(trade: JournalTrade) -> str | None:
    ratio = loss_risk_ratio(trade)
    if ratio is None:
        return None
    if ratio < 0.25:
        return "<25%"
    if ratio < 0.50:
        return "25-50%"
    if ratio < 0.70:
        return "50-70%"
    if ratio < 0.90:
        return "70-90%"
    return "90%+"


def is_rolled_defined_risk(trade: JournalTrade) -> bool:
    if (trade.strategy_type or "") in UNDEFINED_RISK_STRATEGIES:
        return False
    notes = trade.notes or ""
    if "roll" in notes.lower():
        return True
    if "[MULTI-ORDER-LIFECYCLE]" not in (trade.tags or ""):
        return False
    if "orders " in notes:
        order_part = notes.split("orders ", 1)[1].split(";", 1)[0].strip()
        order_ids = [part for part in order_part.split("+") if part.strip()]
        return len(order_ids) >= 3
    return False


def holding_bucket(trade: JournalTrade) -> str | None:
    days = holding_days(trade)
    if days is None:
        return None
    if days <= 1:
        return "0-1d"
    if days <= 7:
        return "2-7d"
    if days <= 21:
        return "8-21d"
    if days <= 45:
        return "22-45d"
    return "45d+"


def entry_weekday(trade: JournalTrade) -> str | None:
    opened_on = _parse_date(trade.opened_at)
    return opened_on.strftime("%a") if opened_on else None


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).date()
    except ValueError:
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None


def close_date(trade: JournalTrade) -> date | None:
    return _parse_date(trade.closed_at)


def close_order_key(trade: JournalTrade) -> tuple[date, int, datetime, str]:
    """Sort full close timestamps first, retaining a stable fallback for date-only data."""
    closed_on = close_date(trade)
    if closed_on is None:
        return (date.max, 2, datetime.max.replace(tzinfo=timezone.utc), trade.trade_id)
    if trade.closed_at and "T" in trade.closed_at:
        try:
            parsed = datetime.fromisoformat(trade.closed_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return (closed_on, 0, parsed.astimezone(timezone.utc), trade.trade_id)
        except ValueError:
            pass
    return (closed_on, 1, datetime.combine(closed_on, time.min, timezone.utc), trade.trade_id)


def is_marker_excluded(trade: JournalTrade) -> bool:
    return any(marker in trade.tags for marker in MARKER_EXCLUSIONS)


def has_unknown_adjustment_pnl(trade: JournalTrade) -> bool:
    return any(marker in trade.tags for marker in UNKNOWN_ADJUSTMENT_PNL_TAGS)


def realized_trades(trades: list[JournalTrade]) -> list[JournalTrade]:
    return [trade for trade in trades if trade.status in REALIZED_STATUSES]


def capital_basis(trade: JournalTrade) -> float | None:
    if trade.opening_side == "DEBIT" and trade.entry_debit:
        basis = trade.entry_debit * max(abs(trade.quantity), 1) * 100
    else:
        basis = trade.max_risk
    return float(basis) if basis is not None and basis > 0 else None


def performance_block(trades: list[JournalTrade]) -> PerformanceBlock:
    closed = realized_trades(trades)
    known = [trade for trade in closed if trade.realised_pnl is not None]
    pnls = [float(trade.realised_pnl) for trade in known]
    winners = [pnl for pnl in pnls if pnl > 0]
    losers = [pnl for pnl in pnls if pnl < 0]
    bases = [(float(trade.realised_pnl), capital_basis(trade)) for trade in known]
    covered = [(pnl, basis) for pnl, basis in bases if basis is not None]
    equity = 0.0
    peak = 0.0
    drawdown = 0.0
    streak = 0
    max_streak = 0
    for trade in sorted(known, key=close_order_key):
        pnl = float(trade.realised_pnl)
        equity += pnl
        peak = max(peak, equity)
        drawdown = min(drawdown, equity - peak)
        if pnl < 0:
            streak += 1
            max_streak = max(max_streak, streak)
        else:
            streak = 0
    held = [days for trade in known if (days := holding_days(trade)) is not None]
    active = [trade for trade in trades if trade.status in OPEN_STATUSES and not is_marker_excluded(trade)]
    open_risk = [float(trade.max_risk) for trade in active if trade.max_risk is not None and trade.max_risk > 0]
    return PerformanceBlock(
        known_closed=len(known), total_closed=len(closed), net_pnl=round(sum(pnls), 2),
        average_pnl=mean(pnls) if pnls else None, expectancy=expectancy(pnls),
        win_rate=(len(winners) / len(pnls)) if pnls else None,
        average_winner=mean(winners) if winners else None,
        average_loser=mean(losers) if losers else None,
        profit_factor=(sum(winners) / abs(sum(losers))) if losers else float("inf") if winners else None,
        return_on_capital=(sum(pnl for pnl, _ in covered) / sum(basis for _, basis in covered)) if covered else None,
        capital_covered=len(covered), open_lifecycles=len(active),
        known_open_risk=round(sum(open_risk), 2), open_risk_covered=len(open_risk),
        max_drawdown=round(drawdown, 2), losing_streak=max_streak,
        average_hold_days=mean(held) if held else None,
        wins=len(winners), losses=len(losers),
    )


def group_performance(trades: list[JournalTrade], key: str) -> dict[str, PerformanceBlock]:
    groups: dict[str, list[JournalTrade]] = {}
    for trade in trades:
        label = (trade.strategy_type if key == "strategy" else trade.symbol.upper()) or "UNKNOWN"
        groups.setdefault(label, []).append(trade)
    return {label: performance_block(items) for label, items in sorted(groups.items())}


def group_performance_by(
    trades: list[JournalTrade], key: Callable[[JournalTrade], str | None]
) -> dict[str, PerformanceBlock]:
    """Group trades by any label; trades whose label is None are left out."""
    groups: dict[str, list[JournalTrade]] = {}
    for trade in trades:
        label = key(trade)
        if label is not None:
            groups.setdefault(label, []).append(trade)
    return {label: performance_block(items) for label, items in sorted(groups.items())}


def close_month_performance(trades: list[JournalTrade], year: int) -> dict[date, PerformanceBlock]:
    groups = {date(year, month, 1): [] for month in range(1, 13)}
    for trade in trades:
        closed_on = close_date(trade)
        if closed_on is not None and closed_on.year == year:
            groups[closed_on.replace(day=1)].append(trade)
    return {month: performance_block(items) for month, items in groups.items()}


def account_projection(
    trades: list[JournalTrade],
    latest_nlv: float | None,
    as_of: date,
) -> AccountProjection:
    if latest_nlv is None:
        return AccountProjection(False, "No verified broker account NLV snapshot is available.")
    completed_end = as_of.replace(day=1)
    eligible = [trade for trade in realized_trades(trades) if close_date(trade) and close_date(trade) < completed_end]
    dated = [trade for trade in eligible if close_date(trade) is not None]
    if not dated:
        return AccountProjection(False, "No dated closed trades exist in completed calendar months.")
    latest_month = (completed_end - timedelta(days=1)).replace(day=1)
    first_month = min(close_date(trade).replace(day=1) for trade in dated)
    months: list[date] = []
    cursor = latest_month
    while cursor >= first_month and len(months) < 12:
        months.append(cursor)
        cursor = (cursor - timedelta(days=1)).replace(day=1)
    months.reverse()
    included = [trade for trade in dated if close_date(trade).replace(day=1) in set(months)]
    known = [trade for trade in included if trade.realised_pnl is not None]
    window_start, window_end = months[0], months[-1]
    if len(months) < 3:
        return AccountProjection(False, "At least 3 completed calendar months of history are required.", len(months), 0.0, len(included), len(known), window_start, window_end)
    if not known:
        return AccountProjection(False, "No known realised P/L exists in the completed-month window.", len(months), 0.0, len(included), 0, window_start, window_end)
    if len(known) / len(included) < 0.5:
        return AccountProjection(False, "Known realised P/L coverage is below 50% of closed rows in the completed-month window.", len(months), 0.0, len(included), len(known), window_start, window_end)
    pnl = round(sum(float(trade.realised_pnl) for trade in known), 2)
    rate = pnl / len(months)
    return AccountProjection(True, lookback_months=len(months), known_pnl=pnl, total_closed=len(included), known_closed=len(known), window_start=window_start, window_end=window_end, monthly_run_rate=rate,
        horizon_3=latest_nlv + rate * 3, horizon_6=latest_nlv + rate * 6, horizon_12=latest_nlv + rate * 12)


def premium_capture(trade: JournalTrade) -> float | None:
    if trade.premium_capture is not None:
        return trade.premium_capture
    if trade.status not in REALIZED_STATUSES or trade.realised_pnl is None or trade.opening_side == "DEBIT":
        return None
    gross_credit = trade.net_opening_cashflow
    if gross_credit is None:
        quantity = abs(trade.quantity)
        if not trade.entry_credit or quantity <= 0:
            return None
        gross_credit = trade.entry_credit * quantity * 100
    if gross_credit <= 0:
        return None
    return trade.realised_pnl / gross_credit


def return_on_debit(trade: JournalTrade) -> float | None:
    if trade.realised_pnl is None or trade.opening_side != "DEBIT" or not trade.entry_debit:
        return None
    gross_debit = trade.entry_debit * max(trade.quantity, 1) * 100
    if gross_debit <= 0:
        return None
    return trade.realised_pnl / gross_debit


def expectancy(pnls: list[float]) -> float | None:
    if not pnls:
        return None
    winners = [pnl for pnl in pnls if pnl > 0]
    losers = [pnl for pnl in pnls if pnl < 0]
    win_rate = len(winners) / len(pnls)
    loss_rate = len(losers) / len(pnls)
    avg_winner = mean(winners) if winners else 0.0
    avg_loser = abs(mean(losers)) if losers else 0.0
    return (avg_winner * win_rate) - (avg_loser * loss_rate)


def stat_block(trades: list[JournalTrade]) -> StatBlock:
    closed = [trade for trade in trades if trade.status in {"CLOSED", "EXPIRED"} and trade.realised_pnl is not None]
    pnls = [float(trade.realised_pnl) for trade in closed if trade.realised_pnl is not None]
    winners = [pnl for pnl in pnls if pnl > 0]
    losers = [pnl for pnl in pnls if pnl < 0]
    holds: list[int] = []
    for trade in closed:
        opened = _parse_date(trade.opened_at)
        closed_at = _parse_date(trade.closed_at)
        if opened and closed_at:
            holds.append((closed_at - opened).days)
    captures = [capture for trade in closed if (capture := premium_capture(trade)) is not None]
    debit_returns = [ret for trade in closed if (ret := return_on_debit(trade)) is not None]
    adjusted = [
        trade
        for trade in trades
        if trade.status == "ADJUSTED" or is_marker_excluded(trade) or has_unknown_adjustment_pnl(trade)
    ]
    return StatBlock(
        trades=len(trades),
        open_trades=sum(
            1
            for trade in trades
            if trade.status in {"OPEN", "ADJUSTED", "REVIEW"}
            and not is_marker_excluded(trade)
        ),
        adjusted_trades=len(adjusted),
        closed_trades=sum(1 for trade in trades if trade.status in {"CLOSED", "EXPIRED"}),
        win_rate=(len(winners) / len(pnls)) if pnls else None,
        total_realised_pnl=sum(pnls),
        average_pnl=mean(pnls) if pnls else None,
        average_hold_days=mean(holds) if holds else None,
        average_premium_capture=mean(captures) if captures else None,
        average_return_on_debit=mean(debit_returns) if debit_returns else None,
        expectancy=expectancy(pnls),
        average_winner=mean(winners) if winners else None,
        average_loser=mean(losers) if losers else None,
        largest_winner=max(winners) if winners else None,
        largest_loser=min(losers) if losers else None,
    )


def group_stats(trades: list[JournalTrade], key: str) -> dict[str, StatBlock]:
    groups: dict[str, list[JournalTrade]] = {}
    for trade in trades:
        if key == "strategy":
            label = trade.strategy_type or "UNKNOWN"
        elif key == "symbol":
            label = trade.symbol or "UNKNOWN"
        elif key == "dte":
            label = dte_bucket(trade.dte_at_entry)
        else:
            label = "UNKNOWN"
        groups.setdefault(label, []).append(trade)
    return {label: stat_block(items) for label, items in sorted(groups.items())}


def best_worst_setup(trades: list[JournalTrade]) -> tuple[str, str]:
    groups: dict[str, list[JournalTrade]] = {}
    for trade in trades:
        if trade.realised_pnl is None:
            continue
        label = f"{trade.symbol} {trade.strategy_type}"
        groups.setdefault(label, []).append(trade)
    if not groups:
        return "UNKNOWN", "UNKNOWN"
    averages = {
        label: mean([float(trade.realised_pnl) for trade in items if trade.realised_pnl is not None])
        for label, items in groups.items()
    }
    best = max(averages, key=averages.get)
    worst = min(averages, key=averages.get)
    return best, worst
