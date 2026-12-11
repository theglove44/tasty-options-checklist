from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date

from journal.models import JournalTrade
from tasty.other_trades.rows import journal_date, other_trades_rows


@dataclass(frozen=True)
class ZeroDteCalendarDay:
    day: date
    in_month: bool
    trades: tuple[JournalTrade, ...]
    realised_pnl: float
    unknown_pnl_count: int

    @property
    def trade_count(self) -> int:
        return len(self.trades)


@dataclass(frozen=True)
class ZeroDteCalendar:
    symbol: str
    month_start: date
    weeks: tuple[tuple[ZeroDteCalendarDay, ...], ...]

    @property
    def days(self) -> dict[date, ZeroDteCalendarDay]:
        return {day.day: day for week in self.weeks for day in week}

    @property
    def realised_pnl(self) -> float:
        return round(sum(day.realised_pnl for week in self.weeks for day in week if day.in_month), 2)

    @property
    def known_trade_count(self) -> int:
        return sum(1 for week in self.weeks for day in week for trade in day.trades if trade.realised_pnl is not None and day.in_month)

    @property
    def unknown_pnl_count(self) -> int:
        return sum(day.unknown_pnl_count for week in self.weeks for day in week if day.in_month)

    @property
    def trade_count(self) -> int:
        return sum(day.trade_count for week in self.weeks for day in week if day.in_month)


def month_end(month_start: date) -> date:
    _, days_in_month = calendar.monthrange(month_start.year, month_start.month)
    return month_start.replace(day=days_in_month)


def shift_dashboard_month(month_start: date, offset: int) -> date:
    month_index = month_start.year * 12 + month_start.month - 1 + offset
    year, zero_based_month = divmod(month_index, 12)
    return date(year, zero_based_month + 1, 1)


def build_other_trades_calendar(trades: list[JournalTrade], month_start: date) -> ZeroDteCalendar:
    end = month_end(month_start)
    grouped: dict[date, list[JournalTrade]] = {}
    # Placed on the close date so day, week and month totals match the close-month view.
    for trade in other_trades_rows(trades):
        closed_on = journal_date(trade.closed_at)
        if trade.status in {"CLOSED", "EXPIRED"} and closed_on is not None and month_start <= closed_on <= end:
            grouped.setdefault(closed_on, []).append(trade)
    cal = calendar.Calendar(firstweekday=calendar.MONDAY)
    weeks: list[tuple[ZeroDteCalendarDay, ...]] = []
    for week in cal.monthdatescalendar(month_start.year, month_start.month):
        days: list[ZeroDteCalendarDay] = []
        for day in week:
            rows = tuple(grouped.get(day, [])) if day.month == month_start.month else ()
            realised = round(sum(float(trade.realised_pnl or 0) for trade in rows), 2)
            unknown = sum(1 for trade in rows if trade.realised_pnl is None)
            days.append(ZeroDteCalendarDay(day, day.month == month_start.month, rows, realised, unknown))
        weeks.append(tuple(days))
    return ZeroDteCalendar("OTHER", month_start, tuple(weeks))


def other_trades_monthly_net(trades: list[JournalTrade], year: int) -> dict[date, float]:
    totals = {date(year, month, 1): 0.0 for month in range(1, 13)}
    for trade in other_trades_rows(trades):
        closed_on = journal_date(trade.closed_at)
        if trade.status not in {"CLOSED", "EXPIRED"} or closed_on is None or closed_on.year != year or trade.realised_pnl is None:
            continue
        month_start = closed_on.replace(day=1)
        totals[month_start] = round(totals[month_start] + float(trade.realised_pnl), 2)
    return totals


def other_trades_close_monthly_net(trades: list[JournalTrade], year: int) -> dict[date, float]:
    return other_trades_monthly_net(trades, year)


def other_trades_monthly_activity(trades: list[JournalTrade], year: int) -> dict[date, tuple[int, int]]:
    """Positions opened and closed per calendar month, each counted by its own date."""
    opened = {date(year, month, 1): 0 for month in range(1, 13)}
    closed = dict(opened)
    for trade in other_trades_rows(trades):
        opened_on = journal_date(trade.opened_at)
        if opened_on is not None and opened_on.year == year:
            opened[opened_on.replace(day=1)] += 1
        closed_on = journal_date(trade.closed_at)
        if trade.status in {"CLOSED", "EXPIRED"} and closed_on is not None and closed_on.year == year:
            closed[closed_on.replace(day=1)] += 1
    return {month: (opened[month], closed[month]) for month in opened}
