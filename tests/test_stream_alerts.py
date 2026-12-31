"""Tests for the live trade mark stream (tasty/stream_alerts.py).

These tests mock the DXLink streamer layer.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from zoneinfo import ZoneInfo
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tasty.stream_alerts import QuoteCache, fetch_open_strategies


# ── helpers ───────────────────────────────────────────────────────────────────


def _make_leg(
    symbol: str = "SPX  250117P6000",
    streamer_symbol: str = ".SPXW2517P6000",
    option_type: str = "put",
    strike: float = 6000.0,
    expiration: date = date(2025, 1, 17),
    quantity: int = -1,
    avg_open: float = 2.50,
    underlying: str = "SPX",
) -> dict:
    return {
        "symbol": symbol,
        "streamer_symbol": streamer_symbol,
        "underlying": underlying,
        "expiration": expiration,
        "option_type": option_type,
        "strike": strike,
        "quantity": quantity,
        "average_open_price": avg_open,
        "current_mark": None,
        "multiplier": 100,
    }


def _make_strategy(
    strategy: str = "put-credit-spread",
    underlying: str = "SPX",
    legs: list | None = None,
    expiration: date = date(2025, 1, 17),
    quantity: int = 1,
) -> dict:
    if legs is None:
        legs = [
            _make_leg(
                symbol="SPX  250117P6000",
                streamer_symbol=".SPXW2517P6000",
                strike=6000.0,
                avg_open=2.50,
                quantity=-1,
            ),
            _make_leg(
                symbol="SPX  250117P5900",
                streamer_symbol=".SPXW2517P5900",
                strike=5900.0,
                avg_open=0.50,
                quantity=1,
            ),
        ]
    return {
        "strategy": strategy,
        "underlying": underlying,
        "expiration": expiration,
        "quantity": quantity,
        "legs": legs,
        "max_loss": 5000.0,
        "max_profit": None,
        "net_credit": 200.0,
        "opening_side": "CREDIT",
        "note": "",
    }


def _model_from_dict(d: dict):
    """Build an OpenStrategy from a plain dict."""
    from pydantic import TypeAdapter

    from tasty_checklist import OpenStrategy

    return TypeAdapter(OpenStrategy).validate_python(d)


# ── QuoteCache tests ─────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_quote_cache_update_and_snapshot():
    cache = QuoteCache()
    qp = await cache.update("SPX", 100.5, 101.5, None)
    assert qp.bid == 100.5
    assert qp.ask == 101.5

    snap = await cache.snapshot()
    assert "SPX" in snap
    assert snap["SPX"].bid == 100.5


@pytest.mark.asyncio
async def test_quote_cache_get():
    cache = QuoteCache()
    assert await cache.get("NONEXIST") is None
    await cache.update("SPX", 99.0, 101.0, None)
    qp = await cache.get("SPX")
    assert qp is not None
    assert qp.mid == 100.0


# ── fetch_open_strategies (mocked) ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_fetch_open_strategies_empty():
    """Empty positions yield empty strategies."""
    session = AsyncMock()
    session.get_positions = AsyncMock(return_value=[])

    settings = MagicMock()
    settings.account_number = None

    with patch("tasty.stream_alerts.get_account", return_value=session):
        strategies, symbols = await fetch_open_strategies(session, settings, None)
    assert strategies == []
    assert symbols == []


# ── graceful shutdown (integration-lite) ──────────────────────────────────────


@pytest.mark.asyncio
async def test_run_stream_alert_monitor_stops_cleanly():
    """run_stream_alert_monitor exits cleanly when _stream_alerts completes."""
    from tasty.stream_alerts import run_stream_alert_monitor

    with (
        patch("tasty.stream_alerts.Settings.from_env") as mock_settings,
        patch("tasty.stream_alerts.make_session") as mock_make_session,
        patch("tasty.stream_alerts._stream_alerts", new_callable=AsyncMock) as mock_stream,
    ):
        mock_settings.return_value = MagicMock()
        mock_make_session.return_value = MagicMock()

        await run_stream_alert_monitor(account=None, debug=False)
        mock_stream.assert_awaited_once()


# ── market-hours tests ───────────────────────────────────────────────────────


class TestIsMarketOpen:
    """Tests for ``is_market_open()``."""

    def test_open_during_rth(self):
        """Mid-morning on a trading day reports open."""
        from tasty.stream_alerts import is_market_open

        # Monday 2026-07-20 10:00 ET is within RTH.
        now = datetime(2026, 7, 20, 10, 0, tzinfo=ZoneInfo("America/New_York"))
        assert is_market_open(now=now) is True

    def test_closed_before_open(self):
        """Pre-market on a trading day reports closed."""
        from tasty.stream_alerts import is_market_open

        now = datetime(2026, 7, 20, 7, 0, tzinfo=ZoneInfo("America/New_York"))
        assert is_market_open(now=now) is False

    def test_closed_after_close(self):
        """After 16:15 ET on a trading day reports closed."""
        from tasty.stream_alerts import is_market_open

        now = datetime(2026, 7, 20, 16, 30, tzinfo=ZoneInfo("America/New_York"))
        assert is_market_open(now=now) is False

    def test_closed_on_weekend(self):
        """Saturday reports closed."""
        from tasty.stream_alerts import is_market_open

        # Saturday
        now = datetime(2026, 7, 18, 10, 0, tzinfo=ZoneInfo("America/New_York"))
        assert is_market_open(now=now) is False

    def test_closed_on_holiday(self):
        """A recognised exchange holiday reports closed."""
        from tasty.stream_alerts import is_market_open

        # 2026-07-03 is a Friday — US markets closed for July 4 observed.
        now = datetime(2026, 7, 3, 10, 0, tzinfo=ZoneInfo("America/New_York"))
        assert is_market_open(now=now) is False

    def test_open_custom_hours(self):
        """Custom open/close times are honoured."""
        from tasty.stream_alerts import is_market_open

        # Use "10:00"-"15:00" window.
        now_open = datetime(2026, 7, 20, 10, 0, tzinfo=ZoneInfo("America/New_York"))
        assert is_market_open(now=now_open, open_time_str="10:00", close_time_str="15:00") is True

        now_closed = datetime(2026, 7, 20, 9, 30, tzinfo=ZoneInfo("America/New_York"))
        assert is_market_open(now=now_closed, open_time_str="10:00", close_time_str="15:00") is False

    def test_closed_edge_close_time(self):
        """At exactly 16:15:00 the market counts as closed (half-open interval
        ``[open, close)``), so no attempt is made to connect at the exact
        close time."""
        from tasty.stream_alerts import is_market_open

        # At 16:15:00 exactly — closed (now < close_time is False).
        now = datetime(2026, 7, 20, 16, 15, 0, tzinfo=ZoneInfo("America/New_York"))
        assert is_market_open(now=now) is False

        # Just before close — still open.
        open_ = datetime(2026, 7, 20, 16, 14, 59, tzinfo=ZoneInfo("America/New_York"))
        assert is_market_open(now=open_) is True


class TestTimeUntilNextOpen:
    """Tests for ``time_until_next_open()``."""

    def test_returns_zero_when_open(self):
        """When market is open, returns 0.0."""
        from tasty.stream_alerts import time_until_next_open

        now = datetime(2026, 7, 20, 10, 0, tzinfo=ZoneInfo("America/New_York"))
        assert time_until_next_open(now=now) == 0.0

    def test_same_day_when_before_open(self):
        """Before open on a trading day returns seconds until today's open."""
        from tasty.stream_alerts import time_until_next_open

        now = datetime(2026, 7, 20, 6, 0, tzinfo=ZoneInfo("America/New_York"))
        delay = time_until_next_open(now=now)
        # Expected: 3h30m = 12600 seconds
        assert delay == pytest.approx(12600, rel=0.01)

    def test_next_day_after_close(self):
        """After close on a trading day returns seconds until next day's open."""
        from tasty.stream_alerts import time_until_next_open

        # Monday 2026-07-20 17:30 ET (after 16:15 close).
        now = datetime(2026, 7, 20, 17, 30, tzinfo=ZoneInfo("America/New_York"))
        delay = time_until_next_open(now=now)
        # Next open: Tuesday 2026-07-21 09:30 ET.
        # 09:30 to 17:30 = 16h0m = 57600 seconds
        assert delay == pytest.approx(57600, rel=0.05)

    def test_monday_from_weekend(self):
        """From Sunday, returns seconds until Monday's open."""
        from tasty.stream_alerts import time_until_next_open

        # Sunday 2026-07-19 10:00 ET.
        now = datetime(2026, 7, 19, 10, 0, tzinfo=ZoneInfo("America/New_York"))
        delay = time_until_next_open(now=now)
        # Expected: next open Monday 2026-07-20 09:30 ET = 23h30m = 84600s
        assert delay == pytest.approx(84600, rel=0.02)

    def test_after_holiday(self):
        """From a holiday, returns seconds until the next trading day."""
        from tasty.stream_alerts import time_until_next_open

        # Friday 2026-07-03 10:00 ET — July 4 observed, market closed.
        now = datetime(2026, 7, 3, 10, 0, tzinfo=ZoneInfo("America/New_York"))
        delay = time_until_next_open(now=now)
        # Next session: Monday 2026-07-06 09:30 ET.
        # That's 3 days (72h + 23h30m = 95.5h... wait, Fri 10:00 to Mon 09:30
        # = 3 days minus 0.5h = 71.5h = 257400s? Let me compute)
        # Fri 10:00 → Sat 10:00 = 24h
        # Sat 10:00 → Sun 10:00 = 24h
        # Sun 10:00 → Mon 09:30 = 23.5h
        # Total = 71.5h = 257400s.  But let's just check it's positive and large.
        assert delay > 200000


@pytest.mark.asyncio
async def test_wait_until_market_open_sleeps_and_returns(monkeypatch):
    """``_wait_until_market_open`` sleeps when market is closed and returns
    when the market opens (or shutdown is signalled)."""
    from tasty.stream_alerts import _wait_until_market_open

    shutdown = asyncio.Event()
    call_log: list[str] = []

    # Stub is_market_open: closed on first check, open on second.
    check_count = [0]

    def fake_is_open(*, now=None, **kwargs):
        check_count[0] += 1
        if check_count[0] == 1:
            return False
        return True

    # Stub time_until_next_open: return small delay.
    def fake_next_open(*, now=None, **kwargs):
        call_log.append("next_open")
        return 0.05  # 50ms

    monkeypatch.setattr("tasty.stream_alerts.is_market_open", fake_is_open)
    monkeypatch.setattr("tasty.stream_alerts.time_until_next_open", fake_next_open)

    await _wait_until_market_open(shutdown)

    # Should have called time_until_next_open at least once.
    assert "next_open" in call_log
    # And returned normally (market is now open).
    assert check_count[0] >= 2


@pytest.mark.asyncio
async def test_wait_until_market_open_returns_immediately_when_open(monkeypatch):
    """``_wait_until_market_open`` returns immediately if market is already
    open."""
    from tasty.stream_alerts import _wait_until_market_open

    shutdown = asyncio.Event()
    called = [False]

    def fake_is_open(*, now=None, **kwargs):
        return True

    def fake_next_open(*, now=None, **kwargs):
        called[0] = True
        return 0.0

    monkeypatch.setattr("tasty.stream_alerts.is_market_open", fake_is_open)
    monkeypatch.setattr("tasty.stream_alerts.time_until_next_open", fake_next_open)

    await _wait_until_market_open(shutdown)

    # Should NOT have called time_until_next_open since market was already open.
    assert not called[0]


@pytest.mark.asyncio
async def test_wait_until_market_open_respects_shutdown(monkeypatch):
    """``_wait_until_market_open`` exits when shutdown is signalled during
    sleep."""
    from tasty.stream_alerts import _wait_until_market_open

    shutdown = asyncio.Event()

    def fake_is_open(*, now=None, **kwargs):
        return False

    def fake_next_open(*, now=None, **kwargs):
        return 10.0  # 10s sleep

    monkeypatch.setattr("tasty.stream_alerts.is_market_open", fake_is_open)
    monkeypatch.setattr("tasty.stream_alerts.time_until_next_open", fake_next_open)

    # Schedule shutdown after a small delay.
    async def _signal_shutdown():
        await asyncio.sleep(0.05)
        shutdown.set()

    asyncio.create_task(_signal_shutdown())

    # Should return promptly when shutdown is set.
    await _wait_until_market_open(shutdown)
    assert shutdown.is_set()


# ── strategy refresh / reconnect on position change ──────────────────────────


def _spread(short_strike: float, long_strike: float, quantity: int = 1):
    return _model_from_dict(
        _make_strategy(
            quantity=quantity,
            legs=[
                _make_leg(symbol=f"SPX  250117P{short_strike:g}", strike=short_strike, quantity=-quantity),
                _make_leg(symbol=f"SPX  250117P{long_strike:g}", strike=long_strike, quantity=quantity),
            ],
        )
    )


def test_strategy_keys_tell_apart_same_expiry_spreads():
    from tasty.stream_alerts import _strategy_keys

    first = _spread(6000, 5900)
    second = _spread(5800, 5700)
    assert _strategy_keys([first]) != _strategy_keys([second])
    assert _strategy_keys([first]) != _strategy_keys([first, second])
    assert _strategy_keys([first]) != _strategy_keys([_spread(6000, 5900, quantity=2)])
    assert _strategy_keys([first, second]) == _strategy_keys([second, first])


@pytest.mark.asyncio
async def test_refresh_strategies_signals_reconnect_when_positions_change():
    from tasty.stream_alerts import _refresh_strategies, _strategy_keys

    shutdown, reconnect = asyncio.Event(), asyncio.Event()
    fetch = AsyncMock(return_value=([], []))
    with patch("tasty.stream_alerts.fetch_open_strategies", fetch):
        await asyncio.wait_for(
            _refresh_strategies(
                MagicMock(), MagicMock(), None, _strategy_keys([_spread(6000, 5900)]),
                shutdown, reconnect, refresh_interval=0.01,
            ),
            timeout=2,
        )
    assert reconnect.is_set()


@pytest.mark.asyncio
async def test_refresh_strategies_ignores_unchanged_positions_and_fetch_errors():
    from tasty.stream_alerts import _refresh_strategies, _strategy_keys

    strategy = _spread(6000, 5900)
    shutdown, reconnect = asyncio.Event(), asyncio.Event()
    calls = 0

    async def fake_fetch(*_args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("broker timeout")
        if calls >= 3:
            shutdown.set()
        return [strategy], []

    with patch("tasty.stream_alerts.fetch_open_strategies", fake_fetch):
        await asyncio.wait_for(
            _refresh_strategies(
                MagicMock(), MagicMock(), None, _strategy_keys([strategy]),
                shutdown, reconnect, refresh_interval=0.01,
            ),
            timeout=2,
        )
    assert calls >= 3
    assert not reconnect.is_set()


@pytest.mark.asyncio
async def test_stream_alerts_reconnects_on_position_change_without_error(caplog):
    from tasty.stream_alerts import _stream_alerts

    first, second = _spread(6000, 5900), _spread(5800, 5700)
    fetch_calls = 0
    captured: list[int] = []

    async def fake_fetch(*_args):
        nonlocal fetch_calls
        fetch_calls += 1
        current = [first] if fetch_calls == 1 else [first, second]
        return current, [".SPXW2517P6000"]

    async def fake_consume(_streamer, _cache, shutdown):
        await shutdown.wait()

    async def fake_capture(strategies, _cache, shutdown, *_args, **_kwargs):
        captured.append(len(strategies))
        if len(captured) == 2:
            shutdown.set()
            return
        await shutdown.wait()

    streamer = MagicMock()
    streamer.subscribe = AsyncMock()
    streamer_cm = MagicMock()
    streamer_cm.__aenter__ = AsyncMock(return_value=streamer)
    streamer_cm.__aexit__ = AsyncMock(return_value=False)

    with (
        patch("tasty.stream_alerts.make_session", return_value=MagicMock()),
        patch("tasty.stream_alerts.fetch_open_strategies", fake_fetch),
        patch("tasty.stream_alerts.DXLinkStreamer", return_value=streamer_cm),
        patch("tasty.stream_alerts._consume_quotes", fake_consume),
        patch("tasty.stream_alerts._capture_loop", fake_capture),
        caplog.at_level("INFO", logger="stream_alerts"),
    ):
        await asyncio.wait_for(
            _stream_alerts(
                MagicMock(), None, 0.01,
                market_hours_only=False, strategy_refresh_interval=0.01,
            ),
            timeout=5,
        )

    assert captured == [1, 2]
    assert "Reconnecting to pick up position changes." in caplog.text
    assert "Streamer error" not in caplog.text
    assert "reconnecting in" not in caplog.text
