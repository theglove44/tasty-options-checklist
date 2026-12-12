"""Real-time streaming alert monitor for open-trade P/L thresholds and new positions.

Uses the tastytrade DXLink WebSocket streamer to receive live quote ticks
for all open option positions, recomputes P/L per strategy on each tick,
and fires Telegram alerts via `send_trade_alerts()` when P/L breaches the
configured thresholds (default: -1.0 MAX LOSS, +0.10/+0.25/+0.40 profit tiers)
or when a position is opened during the current US equity options session.

Deduplication is handled by the existing cooldown/state logic in
`tasty/telegram_alerts.py`.  The streamer runs as a long-lived background
process with exponential-backoff reconnection and graceful shutdown on
SIGINT/SIGTERM.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import time
from contextlib import suppress
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from tastytrade import DXLinkStreamer
from tastytrade.dxfeed import Quote

from tastytrade import DXLinkStreamer
from tastytrade.dxfeed import Quote

# Re-exported models and helpers from the main checklist.
# These are safe to import — no circular dependency since stream_alerts
# is not imported by tasty_checklist.py (only called via CLI dispatch).
from tasty_checklist import (
    OpenStrategy,
    PositionLeg,
    QuotePoint,
    Settings,
    closing_mark_value,
    get_account,
    group_open_strategies,
    is_option_position,
    make_session,
    position_to_leg,
    record_open_trade_marks,
    resolve_position_streamers,
    strategy_entry_credit,
    strategy_entry_debit,
    strategy_live_pnl_natural,
    strategy_pnl_pct_natural,
    unwrap_sdk,
)
from tasty.telegram_alerts import (
    NEW_POSITION_ALERT,
    TelegramConfig,
    TelegramConfigError,
    _alert_key,
    evaluate_alerts,
    send_trade_alerts,
)


logger = logging.getLogger("stream_alerts")

# Default evaluation interval in seconds between P/L threshold checks.
DEFAULT_EVAL_INTERVAL_SECONDS = 2.0

# Number of consecutive evaluation ticks a profit/loss threshold must be
# breached before a Telegram alert is sent.  Prevents a single transient
# quote blip (e.g. a wide-spread mid tick) from waking you up.
DEFAULT_CONSECUTIVE_TICKS = 3

# Reconnection back-off range (seconds).
RECONNECT_BASE_DELAY = 1.0
RECONNECT_MAX_DELAY = 60.0

# Interval (seconds) between strategy re-fetches.  If open positions change
# (newly opened or fully closed), the streamer reconnects to pick up the
# updated set.  Prevents stale alerts on positions already closed at the
# broker.
DEFAULT_STRATEGY_REFRESH_INTERVAL = 60.0

# Default US equity options market hours (Eastern Time).
DEFAULT_MARKET_OPEN = "09:30"
DEFAULT_MARKET_CLOSE = "16:15"
DEFAULT_MARKET_TZ = "America/New_York"
DEFAULT_MARKET_CALENDAR = "NYSE"

# Log format for a streaming process.
_LOG_FMT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


# ── market-hours helpers ────────────────────────────────────────────────────────


def _load_calendar(calendar_name: str = DEFAULT_MARKET_CALENDAR):
    """Load an exchange_calendars calendar, returning None on failure."""
    try:
        import exchange_calendars as ec

        return ec.get_calendar(calendar_name)
    except Exception as exc:
        logger.warning("Failed to load market calendar '%s': %s", calendar_name, exc)
        return None


def _parse_time_str(s: str) -> tuple[int, int]:
    """Parse "HH:MM" into (hour, minute)."""
    parts = s.split(":")
    return int(parts[0]), int(parts[1])


def is_market_open(
    now: datetime | None = None,
    calendar_name: str = DEFAULT_MARKET_CALENDAR,
    open_time_str: str = DEFAULT_MARKET_OPEN,
    close_time_str: str = DEFAULT_MARKET_CLOSE,
    tz_name: str = DEFAULT_MARKET_TZ,
) -> bool:
    """Check if the US equity options market is currently open.

    Uses ``exchange_calendars`` (NYSE calendar) to validate the trading day,
    then checks the configurable open/close window in the target timezone.
    Returns ``True`` during RTH, ``False`` on weekends, holidays, and outside
    the open/close window.  Falls back to ``True`` if the calendar cannot be
    loaded (no false positives for critical alerting).
    """
    tz = ZoneInfo(tz_name)
    if now is None:
        now = datetime.now(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    now_ny = now.astimezone(tz)

    cal = _load_calendar(calendar_name)
    if cal is None:
        return True  # fallback: assume open

    # Is today a valid trading session (not weekend/holiday)?
    if not cal.is_session(now_ny.date()):
        return False

    open_hm = _parse_time_str(open_time_str)
    close_hm = _parse_time_str(close_time_str)

    today_open = datetime(
        now_ny.year, now_ny.month, now_ny.day, open_hm[0], open_hm[1], tzinfo=tz
    )
    today_close = datetime(
        now_ny.year, now_ny.month, now_ny.day, close_hm[0], close_hm[1], tzinfo=tz
    )

    return today_open <= now_ny < today_close


def time_until_next_open(
    now: datetime | None = None,
    calendar_name: str = DEFAULT_MARKET_CALENDAR,
    open_time_str: str = DEFAULT_MARKET_OPEN,
    tz_name: str = DEFAULT_MARKET_TZ,
) -> float:
    """Seconds until the next US equity options market open.

    Returns 0.0 if the market is currently open.  Uses the NYSE calendar to
    find the next trading session and the configured ``open_time_str``.
    Falls back to 0.0 if the calendar cannot be loaded.
    """
    tz = ZoneInfo(tz_name)
    if now is None:
        now = datetime.now(tz)
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    now_ny = now.astimezone(tz)

    cal = _load_calendar(calendar_name)
    if cal is None:
        return 0.0  # fallback: no delay

    open_hm = _parse_time_str(open_time_str)

    # Build today's open datetime.
    today_open = datetime(
        now_ny.year, now_ny.month, now_ny.day, open_hm[0], open_hm[1], tzinfo=tz
    )

    # If we're before today's open and today is a session, next open is today.
    if now_ny < today_open and cal.is_session(now_ny.date()):
        return (today_open - now_ny).total_seconds()

    # Otherwise, find the next trading session via the calendar.
    next_open_utc = cal.next_open(pd.Timestamp(now_ny.replace(tzinfo=None)))
    # next_open_utc is a pd.Timestamp in UTC (e.g. 13:30:00+00:00 for 09:30 ET).
    next_open_dt = next_open_utc.to_pydatetime()

    delay = (next_open_dt - now_ny).total_seconds()
    return max(delay, 0.0)


async def _wait_until_market_open(
    shutdown: asyncio.Event,
    calendar_name: str = DEFAULT_MARKET_CALENDAR,
    open_time_str: str = DEFAULT_MARKET_OPEN,
    close_time_str: str = DEFAULT_MARKET_CLOSE,
    tz_name: str = DEFAULT_MARKET_TZ,
) -> None:
    """Block until the market opens, sleeping efficiently through closed hours.

    Logs a clear message before sleeping.  Returns immediately if the market
    is already open or if shutdown is requested.
    """
    if is_market_open(
        calendar_name=calendar_name,
        open_time_str=open_time_str,
        close_time_str=close_time_str,
        tz_name=tz_name,
    ):
        return

    while not shutdown.is_set():
        delay = time_until_next_open(
            calendar_name=calendar_name,
            open_time_str=open_time_str,
            tz_name=tz_name,
        )
        if delay <= 0:
            return  # market just opened

        next_open_dt = datetime.now(ZoneInfo(tz_name)) + timedelta(seconds=delay)
        next_open_str = next_open_dt.strftime("%H:%M %Z on %Y-%m-%d")
        logger.info(
            "Market closed (or not open at %s); sleeping %.0f seconds until %s.",
            open_time_str,
            delay,
            next_open_str,
        )

        try:
            await asyncio.wait_for(shutdown.wait(), timeout=delay)
        except asyncio.TimeoutError:
            # Woke up naturally — re-check market status.
            if is_market_open(
                calendar_name=calendar_name,
                open_time_str=open_time_str,
                close_time_str=close_time_str,
                tz_name=tz_name,
            ):
                return
            # Still closed; loop again with refreshed delay.
            continue

        # Shutdown was requested.
        break


# ── position-fetch helpers (no quotes / greeks — just legs + strategies) ──────


async def fetch_open_strategies(
    session: Any,
    settings: Settings,
    account_number: str | None,
) -> tuple[list[OpenStrategy], list[str]]:
    """Fetch open option positions, group into strategies, return streamer symbols.

    Does *not* fetch quotes or greeks — that's the streaming layer's job.
    Returns ``(strategies, streamer_symbols)``.
    """
    account = await get_account(session, settings, account_number)
    if not account:
        logger.warning("No account found; returning empty strategies.")
        return [], []

    positions = await unwrap_sdk(account.get_positions(session))
    option_positions = [p for p in positions if is_option_position(p)]

    streamers = await resolve_position_streamers(session, option_positions)
    legs: list[PositionLeg] = []
    for pos in option_positions:
        leg = position_to_leg(pos, streamers.get(str(getattr(pos, "symbol", ""))))
        if leg is not None:
            legs.append(leg)

    strategies = group_open_strategies(legs)
    streamer_symbols = sorted(
        {leg.streamer_symbol for leg in legs if leg.streamer_symbol}
    )
    logger.info(
        "Fetched %d strategies, %d streamer symbols.",
        len(strategies),
        len(streamer_symbols),
    )
    return strategies, streamer_symbols


# ── quote cache ──────────────────────────────────────────────────────────────


class QuoteCache:
    """Thread-safe (asyncio) in-memory cache of the latest quote per symbol."""

    def __init__(self) -> None:
        self._quotes: dict[str, QuotePoint] = {}
        self._received_at: dict[str, float] = {}
        self._lock = asyncio.Lock()

    async def update(self, symbol: str, bid: float | None, ask: float | None, last: float | None) -> QuotePoint:
        qp = QuotePoint(symbol=symbol, bid=bid, ask=ask, last=last)
        async with self._lock:
            self._quotes[symbol] = qp
            self._received_at[symbol] = time.monotonic()
        return qp

    async def snapshot(self) -> dict[str, QuotePoint]:
        async with self._lock:
            return dict(self._quotes)

    async def fresh_snapshot(self, max_age: float) -> dict[str, QuotePoint]:
        cutoff = time.monotonic() - max_age
        async with self._lock:
            return {symbol: quote for symbol, quote in self._quotes.items() if self._received_at[symbol] >= cutoff}

    async def get(self, symbol: str) -> QuotePoint | None:
        async with self._lock:
            return self._quotes.get(symbol)


# ── alert evaluation ─────────────────────────────────────────────────────────


def _pnl_pct(pnl: float | None, strategy: OpenStrategy) -> float | None:
    """Compute P/L percentage relative to the strategy's entry credit or debit.

    Handles defined-risk credit spreads, debit spreads, long options, and
    complex multi-leg strategies (e.g. butterflies) that the main classifier
    marks as ``unknown-complex``.
    """
    if pnl is None:
        return None

    # 1) Known credit-spread entry credit.
    credit = strategy_entry_credit(strategy)
    if credit is not None and credit > 0:
        return round(pnl / credit, 4)

    # 2) Known debit-spread / butterfly entry debit.
    debit = strategy_entry_debit(strategy)
    if debit is not None and debit > 0:
        return round(pnl / debit, 4)

    # 3) Fallback to the strategy's stored net credit (positive = credit,
    #    negative = debit; use absolute value for the denominator).
    net_credit = getattr(strategy, "net_credit", None)
    if isinstance(net_credit, (int, float)) and net_credit != 0:
        return round(pnl / abs(net_credit), 4)

    return None


def _max_risk(strategy: OpenStrategy) -> float | None:
    """Best-effort max risk for alert context.

    For credit spreads ``strategy.max_loss`` is populated by the classifier.
    For debit spreads / butterflies the max risk is the entry debit.
    """
    if strategy.max_loss is not None:
        return strategy.max_loss
    debit = strategy_entry_debit(strategy)
    if debit is not None and debit > 0:
        return debit
    net_credit = getattr(strategy, "net_credit", None)
    if isinstance(net_credit, (int, float)) and net_credit < 0:
        return abs(net_credit)
    return None


def evaluate_strategies(
    strategies: list[OpenStrategy],
    quotes: dict[str, QuotePoint],
) -> list[dict[str, Any]]:
    """Build monitor-row-like dicts for alert evaluation.

    Returns a list of dicts suitable for ``send_trade_alerts()``.
    """
    rows: list[dict[str, Any]] = []
    for strategy in strategies:
        pnl = strategy_live_pnl_natural(strategy, quotes)
        pnl_pct_val = strategy_pnl_pct_natural(strategy, quotes)
        # Determine a coarse status/action just for alert context.
        if pnl is not None and pnl_pct_val is not None and pnl_pct_val <= -1.0:
            status, action = "MAX LOSS", "Review loss / close"
        elif pnl is not None and pnl_pct_val is not None and pnl_pct_val >= 0.5:
            status, action = "PROFIT TARGET", "Close near target"
        else:
            status, action = "HOLD", "Hold - no action"

        legs_data = [
            {
                "symbol": leg.symbol,
                "streamer_symbol": leg.streamer_symbol,
                "strike": leg.strike,
                "quantity": leg.quantity,
                "option_type": leg.option_type,
            }
            for leg in strategy.legs
        ]
        current_mark = closing_mark_value(strategy, quotes)
        created_at = strategy.created_at
        rows.append(
            {
                "symbol": strategy.underlying.upper(),
                "strategy": strategy.strategy,
                "expiration": strategy.expiration.isoformat(),
                "dte": (strategy.expiration - date.today()).days,
                "quantity": strategy.quantity,
                "entry_credit": strategy_entry_credit(strategy),
                "current_mark": current_mark,
                "pnl": pnl,
                "pnl_pct": pnl_pct_val,
                "max_risk": _max_risk(strategy),
                "status": status,
                "action": action,
                "legs": legs_data,
                "created_at": created_at.isoformat() if created_at is not None else None,
            }
        )
    return rows


def _strategy_key(strategy: OpenStrategy) -> str:
    """Stable identity key for a strategy, used for change detection.

    Includes every leg and its size, so two same-expiry spreads on one
    underlying, or a partial close, still count as a change.
    """
    legs = ",".join(sorted(f"{leg.symbol.strip()}x{leg.quantity}" for leg in strategy.legs))
    return f"{strategy.underlying}::{strategy.strategy}::{strategy.expiration}::{strategy.quantity}::{legs}"


def _strategy_keys(strategies: list[OpenStrategy]) -> tuple[str, ...]:
    # Sorted tuple rather than a set, so duplicate strategies still count.
    return tuple(sorted(_strategy_key(s) for s in strategies))


# ── strategy refresh ─────────────────────────────────────────────────────────


async def _refresh_strategies(
    session: Any,
    settings: Settings,
    account_number: str | None,
    initial_keys: tuple[str, ...],
    shutdown: asyncio.Event,
    reconnect: asyncio.Event,
    refresh_interval: float = DEFAULT_STRATEGY_REFRESH_INTERVAL,
) -> None:
    """Periodically re-fetch open strategies and signal *reconnect* on change.

    Runs as a background task alongside the consumer and evaluator.  When the
    set of open strategies differs from *initial_keys* (including the case
    where all positions have been closed), sets *reconnect* so the outer
    streaming loop tears down the DXLink connection and re-fetches without
    back-off.
    """
    while not shutdown.is_set() and not reconnect.is_set():
        try:
            await asyncio.wait_for(
                _wait_shutdown_or_timeout(shutdown, refresh_interval),
                timeout=refresh_interval + 5.0,
            )
        except asyncio.TimeoutError:
            pass
        if shutdown.is_set() or reconnect.is_set():
            break

        try:
            new_strategies, _new_symbols = await fetch_open_strategies(
                session, settings, account_number,
            )
        except Exception as exc:
            logger.warning("Strategy refresh fetch failed: %s", exc)
            continue

        new_keys = _strategy_keys(new_strategies)
        if new_keys != initial_keys:
            logger.info(
                "Strategies changed (%d → %d); triggering reconnect.",
                len(initial_keys),
                len(new_keys),
            )
            reconnect.set()
            break


# ── main streaming loop ──────────────────────────────────────────────────────


async def _consume_quotes(
    streamer: DXLinkStreamer,
    cache: QuoteCache,
    shutdown: asyncio.Event,
) -> None:
    """Read Quote events from the streamer and populate *cache*."""
    try:
        async for quote in streamer.listen(Quote):
            if shutdown.is_set():
                break
            symbol = getattr(quote, "event_symbol", None)
            if symbol is None:
                continue
            bid = _to_float(getattr(quote, "bid_price", None))
            ask = _to_float(getattr(quote, "ask_price", None))
            last = _to_float(getattr(quote, "price", None))
            await cache.update(str(symbol), bid, ask, last)
    except asyncio.CancelledError:
        pass


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    return float(val)


def _gate_rows_by_consecutive_ticks(
    rows: list[dict[str, Any]],
    candidates: list[tuple[dict[str, Any], str]],
    consecutive_counts: dict[tuple[str, str], int],
    required_consecutive_ticks: int,
) -> tuple[list[dict[str, Any]], dict[tuple[str, str], int]]:
    """Return rows gated by consecutive-threshold ripeness and updated counts.

    A profit/loss alert is only allowed to fire once its tier has been
    triggered for ``required_consecutive_ticks`` evaluation cycles in a row.
    New-position alerts are not gated.
    """
    updated_counts = dict(consecutive_counts)
    triggered: set[tuple[str, str]] = set()
    for row, alert_type in candidates:
        if alert_type == NEW_POSITION_ALERT:
            continue
        key = _alert_key(row)
        triggered.add((key, alert_type))
        updated_counts[(key, alert_type)] = updated_counts.get((key, alert_type), 0) + 1

    # Reset counts for alerts that are no longer triggered.
    for stale_key in list(updated_counts):
        if stale_key not in triggered:
            del updated_counts[stale_key]

    # A row is "ripe" only if its highest currently triggered tier has been
    # triggered for the required number of consecutive ticks.
    ripe_keys: set[str] = set()
    for row, alert_type in candidates:
        if alert_type == NEW_POSITION_ALERT:
            continue
        key = _alert_key(row)
        if updated_counts.get((key, alert_type), 0) >= required_consecutive_ticks:
            ripe_keys.add(key)

    gated_rows: list[dict[str, Any]] = []
    for row in rows:
        key = _alert_key(row)
        if key in ripe_keys:
            gated_rows.append(row)
        else:
            gated = dict(row)
            gated["pnl"] = None
            gated["pnl_pct"] = None
            gated_rows.append(gated)

    return gated_rows, updated_counts


async def _evaluation_loop(
    strategies: list[OpenStrategy],
    cache: QuoteCache,
    shutdown: asyncio.Event,
    eval_interval: float,
    telegram_config: TelegramConfig,
    state_path: str | None,
    market_hours_only: bool = True,
    calendar_name: str = DEFAULT_MARKET_CALENDAR,
    open_time_str: str = DEFAULT_MARKET_OPEN,
    close_time_str: str = DEFAULT_MARKET_CLOSE,
    tz_name: str = DEFAULT_MARKET_TZ,
    required_consecutive_ticks: int = DEFAULT_CONSECUTIVE_TICKS,
    source_account: str | None = None,
) -> None:
    """Periodically evaluate strategies against latest quotes and fire alerts.

    Profit/loss alerts are gated by ``required_consecutive_ticks``: a row must
    breach its highest currently triggered tier for that many evaluation ticks
    in a row before any profit/loss message is sent.  This prevents a single
    transient quote blip (e.g. a wide mid) from firing alerts.  New-position
    alerts are not gated.
    """
    last_eval = 0.0
    last_capture = -float("inf")
    capture_task: asyncio.Task | None = None
    consecutive_counts: dict[tuple[str, str], int] = {}

    while not shutdown.is_set():
        now_wall = time.monotonic()
        if now_wall - last_eval < eval_interval:
            await asyncio.sleep(0.2)
            continue

        last_eval = now_wall

        # Check if market is still open (only when market-hours-only is on).
        if market_hours_only and not is_market_open(
            calendar_name=calendar_name,
            open_time_str=open_time_str,
            close_time_str=close_time_str,
            tz_name=tz_name,
        ):
            logger.info(
                "Market closed (outside %s-%s %s); stopping streamer gracefully.",
                open_time_str,
                close_time_str,
                tz_name,
            )
            shutdown.set()
            break

        quotes = await cache.snapshot()
        if not quotes:
            continue

        if source_account and now_wall - last_capture >= 60 and (capture_task is None or capture_task.done()):
            fresh_quotes = await cache.fresh_snapshot(max_age=90)
            last_capture = now_wall
            capture_task = asyncio.create_task(asyncio.to_thread(
                record_open_trade_marks, strategies, fresh_quotes, source_account,
                "alert-stream", datetime.now(timezone.utc),
            ))

        rows = evaluate_strategies(strategies, quotes)
        candidates = evaluate_alerts(rows)
        gated_rows, consecutive_counts = _gate_rows_by_consecutive_ticks(
            rows,
            candidates,
            consecutive_counts,
            required_consecutive_ticks,
        )

        state_path_obj = Path(os.getenv("TELEGRAM_ALERT_STATE_PATH", ".telegram-alert-state.json"))
        if not state_path_obj.is_absolute():
            state_path_obj = Path.cwd() / state_path_obj
        try:
            sent = send_trade_alerts(
                gated_rows,
                config=telegram_config,
                state_path=state_path_obj,
            )
        except TelegramConfigError as exc:
            logger.error("Telegram config error: %s", exc)
            continue
        except Exception as exc:
            logger.exception("Telegram alert send failed: %s", exc)
            continue

        if sent:
            logger.info(
                "Sent %d alert(s): %s",
                len(sent),
                [f"{a[1]}: {a[0].get('symbol')}" for a in sent],
            )
        elif rows and any(r.get("pnl_pct") is not None for r in rows):
            worst = min(
                (r for r in rows if r.get("pnl_pct") is not None),
                key=lambda r: float(r["pnl_pct"]),
            )
            logger.debug(
                "No alerts sent; worst position %s at %.0f%% P/L.",
                worst.get("symbol"),
                float(worst["pnl_pct"]) * 100,
            )


async def _stream_alerts(
    settings: Settings,
    account_number: str | None,
    eval_interval: float,
    telegram_config: TelegramConfig,
    market_hours_only: bool = True,
    calendar_name: str = DEFAULT_MARKET_CALENDAR,
    open_time_str: str = DEFAULT_MARKET_OPEN,
    close_time_str: str = DEFAULT_MARKET_CLOSE,
    tz_name: str = DEFAULT_MARKET_TZ,
    required_consecutive_ticks: int = DEFAULT_CONSECUTIVE_TICKS,
    strategy_refresh_interval: float = DEFAULT_STRATEGY_REFRESH_INTERVAL,
) -> None:
    """Full streaming lifecycle: connect, subscribe, evaluate, reconnect.

    When ``market_hours_only`` is True (default), the loop gates on market
    hours: it sleeps efficiently through weekends, holidays, and overnight.
    When the market closes at the end of the day, the evaluator sets
    ``shutdown``, the streamer disconnects cleanly, and the gate at the top
    of this loop sleeps until the next open.  On SIGINT/SIGTERM the loop
    exits immediately.
    """
    shutdown = asyncio.Event()
    # Set by the strategy refresher when open positions change.
    reconnect = asyncio.Event()

    def _handle_signal() -> None:
        logger.info("Shutdown signal received; stopping streamer.")
        shutdown.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_signal)
        except NotImplementedError:
            pass

    session = make_session(settings)
    source_account = account_number or settings.account_number

    # Outer loop: runs forever until external shutdown.  Market-close
    # detection clears shutdown internally so we can gate on it in the
    # market-hours check at the top of each iteration.
    while True:
        # ── External shutdown check ────────────────────────────────────────
        if shutdown.is_set():
            logger.info("Shutdown flag set; exiting streamer.")
            break

        # ── Market-hours gate — wait if closed ─────────────────────────────
        if market_hours_only:
            await _wait_until_market_open(
                shutdown,
                calendar_name=calendar_name,
                open_time_str=open_time_str,
                close_time_str=close_time_str,
                tz_name=tz_name,
            )
            if shutdown.is_set():
                continue  # re-check external shutdown at top of loop

        delay = RECONNECT_BASE_DELAY

        try:
            # 1. Fetch current positions and strategies.
            strategies, streamer_symbols = await fetch_open_strategies(
                session, settings, account_number
            )
            if not strategies:
                logger.info("No open positions; sleeping 30s before re-check.")
                with suppress(asyncio.CancelledError):
                    await asyncio.wait_for(
                        _wait_shutdown_or_timeout(shutdown, 30.0),
                        timeout=35.0,
                    )
                continue

            if not source_account:
                with suppress(Exception):
                    account = await asyncio.wait_for(get_account(session, settings, account_number), timeout=2.0)
                    source_account = getattr(account, "account_number", None)

            # 2. Subscribe and stream.
            cache = QuoteCache()
            async with DXLinkStreamer(session) as streamer:
                logger.info(
                    "DXLink streamer connected. Subscribing to %d symbols.",
                    len(streamer_symbols),
                )
                await streamer.subscribe(Quote, streamer_symbols, refresh_interval=0.5)
                # Optional underlying quotes must not break option alerts.
                with suppress(Exception):
                    await asyncio.wait_for(
                        streamer.subscribe(Quote, sorted({strategy.underlying for strategy in strategies})),
                        timeout=2.0,
                    )

                initial_keys = _strategy_keys(strategies)
                consumer = asyncio.create_task(
                    _consume_quotes(streamer, cache, shutdown)
                )
                evaluator = asyncio.create_task(
                    _evaluation_loop(
                        strategies,
                        cache,
                        shutdown,
                        eval_interval,
                        telegram_config,
                        state_path=None,
                        market_hours_only=market_hours_only,
                        calendar_name=calendar_name,
                        open_time_str=open_time_str,
                        close_time_str=close_time_str,
                        tz_name=tz_name,
                        required_consecutive_ticks=required_consecutive_ticks,
                        source_account=source_account,
                    )
                )
                refresher = asyncio.create_task(
                    _refresh_strategies(
                        session,
                        settings,
                        account_number,
                        initial_keys,
                        shutdown,
                        reconnect,
                        refresh_interval=strategy_refresh_interval,
                    )
                )

                try:
                    # Wait for shutdown, reconnect, or any task failure.
                    done, _ = await asyncio.wait(
                        [consumer, evaluator, refresher],
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    # Propagate any exception from finished tasks.
                    for task in done:
                        if task.exception() is not None:
                            raise task.exception()  # type: ignore[misc]
                except asyncio.CancelledError:
                    pass
                finally:
                    consumer.cancel()
                    evaluator.cancel()
                    refresher.cancel()
                    with suppress(asyncio.CancelledError):
                        await asyncio.gather(
                            consumer, evaluator, refresher, return_exceptions=True
                        )

            # ── Post-stream handling ───────────────────────────────────────
            if reconnect.is_set():
                # Position change detected by the refresh task — skip back-off
                # and re-enter the outer loop immediately to re-fetch.
                logger.info("Reconnecting to pick up position changes.")
                reconnect.clear()
                continue

            if shutdown.is_set():
                # Could be external signal (SIGINT/SIGTERM) or market close
                # (evaluator saw close_time pass).  Distinguish:
                # - If market_hours_only is on and market is closed now, it's
                #   a market close: go back to the gate via the top of loop.
                # - Otherwise it's an external shutdown: break.
                if (
                    market_hours_only
                    and not is_market_open(
                        calendar_name=calendar_name,
                        open_time_str=open_time_str,
                        close_time_str=close_time_str,
                        tz_name=tz_name,
                    )
                ):
                    logger.info(
                        "Market close detected; clearing shutdown flag and "
                        "returning to market-hours gate."
                    )
                    shutdown.clear()
                    continue
                logger.info("External shutdown; exiting streamer.")
                break

            # Unexpected disconnect — reconnect with back-off.
            logger.info("Streamer disconnected; reconnecting in %.1fs.", delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX_DELAY)

        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.exception("Streamer error: %s", exc)
            if shutdown.is_set():
                break
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX_DELAY)


async def _wait_shutdown_or_timeout(shutdown: asyncio.Event, timeout: float) -> None:
    try:
        await asyncio.wait_for(shutdown.wait(), timeout=timeout)
    except asyncio.TimeoutError:
        pass


# ── public entry point ────────────────────────────────────────────────────────


async def run_stream_alert_monitor(
    *,
    account: str | None = None,
    eval_interval: float = DEFAULT_EVAL_INTERVAL_SECONDS,
    debug: bool = False,
    market_hours_only: bool = True,
    market_open_time: str = DEFAULT_MARKET_OPEN,
    market_close_time: str = DEFAULT_MARKET_CLOSE,
    timezone: str = DEFAULT_MARKET_TZ,
    required_consecutive_ticks: int | None = None,
    strategy_refresh_interval: float = DEFAULT_STRATEGY_REFRESH_INTERVAL,
) -> None:
    """Entry point: load config, authenticate, and start the streaming alert loop.

    Args:
        account: Override account number (else env/best guess).
        eval_interval: Seconds between P/L threshold evaluations.
        debug: Enable debug logging.
        market_hours_only: When True, gate streaming to US equity options RTH.
        market_open_time: Market open time as "HH:MM" in *timezone*.
        market_close_time: Market close time as "HH:MM" in *timezone*.
        timezone: IANA timezone name (default ``America/New_York``).
        required_consecutive_ticks: Number of consecutive evaluation ticks a
            profit/loss threshold must hold before an alert fires.  Defaults to
            the ``TELEGRAM_ALERT_CONSECUTIVE_TICKS`` env var or 3.
        strategy_refresh_interval: Seconds between strategy re-fetches.
            When positions change the streamer reconnects cleanly (no back-off).
            Default: 60.
    """
    if required_consecutive_ticks is None:
        try:
            required_consecutive_ticks = int(
                os.getenv("TELEGRAM_ALERT_CONSECUTIVE_TICKS", str(DEFAULT_CONSECUTIVE_TICKS))
            )
        except ValueError:
            required_consecutive_ticks = DEFAULT_CONSECUTIVE_TICKS
    required_consecutive_ticks = max(1, required_consecutive_ticks)

    level = logging.DEBUG if debug else logging.INFO

    # Ensure our logger always has a handler; calling basicConfig is a no-op if
    # another library (e.g. tastytrade) already configured the root logger.
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(_LOG_FMT))
        logger.addHandler(handler)
    logger.setLevel(level)

    settings = Settings.from_env()
    telegram_config = TelegramConfig.from_env()
    logger.info(
        "Starting stream alert monitor for account %s "
        "(eval every %.1fs, consecutive-ticks=%d, market-hours-only=%s, hours=%s-%s %s).",
        account or settings.account_number or "default",
        eval_interval,
        required_consecutive_ticks,
        market_hours_only,
        market_open_time,
        market_close_time,
        timezone,
    )

    await _stream_alerts(
        settings,
        account,
        eval_interval,
        telegram_config,
        market_hours_only=market_hours_only,
        open_time_str=market_open_time,
        close_time_str=market_close_time,
        tz_name=timezone,
        required_consecutive_ticks=required_consecutive_ticks,
        strategy_refresh_interval=strategy_refresh_interval,
    )
    logger.info("Stream alert monitor stopped cleanly.")


# ── standalone CLI (also usable from systemd) ────────────────────────────────


def main() -> None:
    """Standalone entry point for ``python -m tasty.stream_alerts``."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="stream-alerts",
        description="Real-time open-trade streaming alert monitor.",
    )
    parser.add_argument("--account", help="tastytrade account number (overrides env).")
    parser.add_argument(
        "--eval-interval",
        type=float,
        default=DEFAULT_EVAL_INTERVAL_SECONDS,
        help=f"Seconds between P/L threshold evaluations (default: {DEFAULT_EVAL_INTERVAL_SECONDS}).",
    )
    parser.add_argument("--debug", action="store_true", help="Enable debug logging.")
    parser.add_argument(
        "--no-market-hours",
        dest="market_hours_only",
        action="store_false",
        help="Disable market-hours gating; stream 24/7.",
    )
    parser.add_argument(
        "--consecutive-ticks",
        type=int,
        default=None,
        help=(
            f"Consecutive evaluation ticks a profit/loss threshold must hold "
            f"before firing (default: env TELEGRAM_ALERT_CONSECUTIVE_TICKS or "
            f"{DEFAULT_CONSECUTIVE_TICKS})."
        ),
    )
    parser.add_argument(
        "--strategy-refresh-interval",
        type=float,
        default=DEFAULT_STRATEGY_REFRESH_INTERVAL,
        help=f"Seconds between open-position re-fetches (default: {DEFAULT_STRATEGY_REFRESH_INTERVAL}).",
    )
    parser.add_argument(
        "--market-open-time",
        default=DEFAULT_MARKET_OPEN,
        help=f"Market open HH:MM in --timezone (default: {DEFAULT_MARKET_OPEN}).",
    )
    parser.add_argument(
        "--market-close-time",
        default=DEFAULT_MARKET_CLOSE,
        help=f"Market close HH:MM in --timezone (default: {DEFAULT_MARKET_CLOSE}).",
    )
    parser.add_argument(
        "--timezone",
        default=DEFAULT_MARKET_TZ,
        help=f"IANA timezone for market hours (default: {DEFAULT_MARKET_TZ}).",
    )
    args = parser.parse_args()

    try:
        asyncio.run(
            run_stream_alert_monitor(
                account=args.account,
                eval_interval=args.eval_interval,
                debug=args.debug,
                market_hours_only=args.market_hours_only,
                market_open_time=args.market_open_time,
                market_close_time=args.market_close_time,
                timezone=args.timezone,
                required_consecutive_ticks=args.consecutive_ticks,
                strategy_refresh_interval=args.strategy_refresh_interval,
            )
        )
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
