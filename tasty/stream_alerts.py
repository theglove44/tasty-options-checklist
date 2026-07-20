"""Real-time streaming alert monitor for open-trade P/L thresholds.

Uses the tastytrade DXLink WebSocket streamer to receive live quote ticks
for all open option positions, recomputes P/L per strategy on each tick,
and fires Telegram alerts via `send_trade_alerts()` when P/L breaches the
configured thresholds (default: -1.0 MAX LOSS, +0.5 PROFIT TARGET).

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
from datetime import date
from pathlib import Path
from typing import Any

from tastytrade import DXLinkStreamer
from tastytrade.dxfeed import Quote

# Re-exported models and helpers from the main checklist.
# These are safe to import — no circular dependency since stream_alerts
# is not imported by tasty_checklist.py (only called via CLI dispatch).
from tasty_checklist import (
    CONTRACT_MULTIPLIER,
    OpenStrategy,
    PositionLeg,
    QuotePoint,
    Settings,
    get_account,
    group_open_strategies,
    is_option_position,
    make_session,
    position_to_leg,
    resolve_position_streamers,
    strategy_entry_credit,
    strategy_entry_debit,
    strategy_live_pnl,
    unwrap_sdk,
)
from tasty.telegram_alerts import (
    TelegramConfig,
    TelegramConfigError,
    send_trade_alerts,
)


logger = logging.getLogger("stream_alerts")

# Default evaluation interval in seconds between P/L threshold checks.
DEFAULT_EVAL_INTERVAL_SECONDS = 2.0

# Reconnection back-off range (seconds).
RECONNECT_BASE_DELAY = 1.0
RECONNECT_MAX_DELAY = 60.0

# Log format for a streaming process.
_LOG_FMT = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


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
        self._lock = asyncio.Lock()

    async def update(self, symbol: str, bid: float | None, ask: float | None, last: float | None) -> QuotePoint:
        qp = QuotePoint(symbol=symbol, bid=bid, ask=ask, last=last)
        async with self._lock:
            self._quotes[symbol] = qp
        return qp

    async def snapshot(self) -> dict[str, QuotePoint]:
        async with self._lock:
            return dict(self._quotes)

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
        pnl = strategy_live_pnl(strategy, quotes)
        pnl_pct_val = _pnl_pct(pnl, strategy)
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
        net_credit_value = strategy_net_credit_value(strategy, quotes)
        rows.append(
            {
                "symbol": strategy.underlying.upper(),
                "strategy": strategy.strategy,
                "expiration": strategy.expiration.isoformat(),
                "dte": (strategy.expiration - date.today()).days,
                "quantity": strategy.quantity,
                "entry_credit": strategy_entry_credit(strategy),
                "current_mark": round(net_credit_value, 2) if net_credit_value is not None else None,
                "pnl": pnl,
                "pnl_pct": pnl_pct_val,
                "max_risk": _max_risk(strategy),
                "status": status,
                "action": action,
                "legs": legs_data,
            }
        )
    return rows


def strategy_net_credit_value(strategy: OpenStrategy, quotes: dict[str, QuotePoint]) -> float | None:
    """Current mark value of the whole strategy (positive = credit, negative = debit)."""
    total = 0.0
    for leg in strategy.legs:
        quote = quotes.get(leg.streamer_symbol)
        if quote is None or quote.mid is None:
            return None
        total += quote.mid * leg.quantity * CONTRACT_MULTIPLIER
    return round(total, 2)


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


async def _evaluation_loop(
    strategies: list[OpenStrategy],
    cache: QuoteCache,
    shutdown: asyncio.Event,
    eval_interval: float,
    telegram_config: TelegramConfig,
    state_path: str | None,
) -> None:
    """Periodically evaluate strategies against latest quotes and fire alerts."""
    last_eval = 0.0
    while not shutdown.is_set():
        now = time.monotonic()
        if now - last_eval < eval_interval:
            await asyncio.sleep(0.2)
            continue

        last_eval = now
        quotes = await cache.snapshot()
        if not quotes:
            continue

        rows = evaluate_strategies(strategies, quotes)
        state_path = Path(os.getenv("TELEGRAM_ALERT_STATE_PATH", ".telegram-alert-state.json"))
        if not state_path.is_absolute():
            state_path = Path.cwd() / state_path
        try:
            sent = send_trade_alerts(
                rows,
                config=telegram_config,
                state_path=state_path,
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
) -> None:
    """Full streaming lifecycle: connect, subscribe, evaluate, reconnect."""
    shutdown = asyncio.Event()

    def _handle_signal() -> None:
        logger.info("Shutdown signal received; stopping streamer.")
        shutdown.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_signal)
        except NotImplementedError:
            # Windows or non-UNIX — fallback to a simple approach
            pass

    session = make_session(settings)
    delay = RECONNECT_BASE_DELAY

    while not shutdown.is_set():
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

            # 2. Subscribe and stream.
            cache = QuoteCache()
            async with DXLinkStreamer(session) as streamer:
                logger.info(
                    "DXLink streamer connected. Subscribing to %d symbols.",
                    len(streamer_symbols),
                )
                await streamer.subscribe(Quote, streamer_symbols, refresh_interval=0.5)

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
                    )
                )

                try:
                    # Wait for shutdown or for either task to fail.
                    done, _ = await asyncio.wait(
                        [consumer, evaluator],
                        return_when=asyncio.FIRST_EXCEPTION,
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
                    with suppress(asyncio.CancelledError):
                        await asyncio.gather(consumer, evaluator, return_exceptions=True)

            # If we get here without shutdown, the connection dropped — reconnect.
            if not shutdown.is_set():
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
) -> None:
    """Entry point: load config, authenticate, and start the streaming alert loop.

    Call this from the CLI or a systemd service.
    """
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
        "Starting stream alert monitor for account %s (eval every %.1fs).",
        account or settings.account_number or "default",
        eval_interval,
    )

    await _stream_alerts(settings, account, eval_interval, telegram_config)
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
    args = parser.parse_args()

    try:
        asyncio.run(
            run_stream_alert_monitor(
                account=args.account,
                eval_interval=args.eval_interval,
                debug=args.debug,
            )
        )
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
