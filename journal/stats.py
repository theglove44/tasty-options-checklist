from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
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


def premium_capture(trade: JournalTrade) -> float | None:
    if trade.realised_pnl is None or trade.opening_side == "DEBIT" or not trade.entry_credit:
        return None
    gross_credit = trade.entry_credit * max(trade.quantity, 1) * 100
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
    losers = [pnl for pnl in pnls if pnl <= 0]
    win_rate = len(winners) / len(pnls)
    loss_rate = len(losers) / len(pnls)
    avg_winner = mean(winners) if winners else 0.0
    avg_loser = abs(mean(losers)) if losers else 0.0
    return (avg_winner * win_rate) - (avg_loser * loss_rate)


def stat_block(trades: list[JournalTrade]) -> StatBlock:
    closed = [trade for trade in trades if trade.status in {"CLOSED", "EXPIRED"} and trade.realised_pnl is not None]
    pnls = [float(trade.realised_pnl) for trade in closed if trade.realised_pnl is not None]
    winners = [pnl for pnl in pnls if pnl > 0]
    losers = [pnl for pnl in pnls if pnl <= 0]
    holds: list[int] = []
    for trade in closed:
        opened = _parse_date(trade.opened_at)
        closed_at = _parse_date(trade.closed_at)
        if opened and closed_at:
            holds.append((closed_at - opened).days)
    captures = [capture for trade in closed if (capture := premium_capture(trade)) is not None]
    debit_returns = [ret for trade in closed if (ret := return_on_debit(trade)) is not None]
    linked_adjustment_tags = ("[POSSIBLE-ADJUSTMENT]", "[ADJ-PNL-UNKNOWN]")
    adjusted = [
        trade
        for trade in trades
        if trade.status == "ADJUSTED" or "[POSSIBLE-ADJUSTMENT]" in trade.tags or "[ADJ-PNL-UNKNOWN]" in trade.tags
    ]
    return StatBlock(
        trades=len(trades),
        open_trades=sum(
            1
            for trade in trades
            if trade.status in {"OPEN", "ADJUSTED", "REVIEW"}
            and not any(tag in trade.tags for tag in linked_adjustment_tags)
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
