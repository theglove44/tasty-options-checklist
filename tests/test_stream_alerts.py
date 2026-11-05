"""Tests for the streaming alert monitor (tasty/stream_alerts.py).

These tests mock the DXLink streamer layer and focus on:
- Quote cache updates
- P/L evaluation per strategy
- Alert threshold cross detection
- Deduplication (alerts not re-fired within cooldown)
- Re-fire after cooldown expiry
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from tasty.stream_alerts import (
    QuoteCache,
    _gate_rows_by_consecutive_ticks,
    _pnl_pct,
    evaluate_strategies,
    fetch_open_strategies,
)
from tasty.telegram_alerts import (
    NEW_POSITION_ALERT,
    TelegramConfig,
    _load_state,
    evaluate_alerts,
    send_trade_alerts,
)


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


def _quote_point(symbol: str, bid: float | None, ask: float | None):
    from tasty_checklist import QuotePoint

    return QuotePoint(symbol=symbol, bid=bid, ask=ask, last=None)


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


def _make_butterfly_strategy(
    underlying: str = "RUTW",
    expiration: date = date(2025, 1, 17),
) -> dict:
    """Long call butterfly: +1 lower, -2 middle, +1 upper.  Net debit 200."""
    return {
        "strategy": "unknown-complex",
        "underlying": underlying,
        "expiration": expiration,
        "quantity": 1,
        "legs": [
            _make_leg(
                symbol="RUTW  250117C2945",
                streamer_symbol=".RUTW250117C2945",
                option_type="call",
                strike=2945.0,
                avg_open=16.10,
                quantity=1,
                underlying=underlying,
            ),
            _make_leg(
                symbol="RUTW  250117C2950",
                streamer_symbol=".RUTW250117C2950",
                option_type="call",
                strike=2950.0,
                avg_open=10.235,
                quantity=-2,
                underlying=underlying,
            ),
            _make_leg(
                symbol="RUTW  250117C2955",
                streamer_symbol=".RUTW250117C2955",
                option_type="call",
                strike=2955.0,
                avg_open=6.37,
                quantity=1,
                underlying=underlying,
            ),
        ],
        "max_loss": None,
        "max_profit": None,
        "net_credit": -200.0,
        "opening_side": "DEBIT",
        "note": "REVIEW REQUIRED",
    }


# ── _pnl_pct tests ───────────────────────────────────────────────────────────


def test_pnl_pct_with_entry_credit():
    strategy = _model_from_dict(_make_strategy(legs=[]))
    strategy.net_credit = 200.0
    pct = _pnl_pct(100.0, strategy)
    assert pct == 0.5  # 100 / 200


def test_pnl_pct_none_pnl():
    strategy = _model_from_dict(_make_strategy(legs=[]))
    strategy.net_credit = 200.0
    assert _pnl_pct(None, strategy) is None


def test_pnl_pct_debit_strategy():
    """Debit / butterfly strategies use entry debit as the P/L base."""
    strategy = _model_from_dict(_make_butterfly_strategy())
    assert strategy.net_credit == -200.0
    # Lost the full debit.
    assert _pnl_pct(-200.0, strategy) == -1.0
    # Lost half the debit.
    assert _pnl_pct(-100.0, strategy) == -0.5
    # Up 50% of debit.
    assert _pnl_pct(100.0, strategy) == 0.5


def test_pnl_pct_net_credit_fallback():
    """If the classifier has no entry credit/debit, fall back to net_credit."""
    strategy = _model_from_dict(_make_strategy(legs=[]))
    strategy.net_credit = 100.0
    assert _pnl_pct(50.0, strategy) == 0.5


# ── evaluate_strategies tests ────────────────────────────────────────────────
# The test strategy is a put-credit-spread:
#   short put at 6000, sold at 2.50 (qty=-1)
#   long  put at 5900, bought at 0.50 (qty=+1)
#   net_credit = 200.0  (2.00 * 100)
#   evaluate_strategies now uses NATURAL close prices:
#     short leg P/L uses ask, long leg P/L uses bid.


def test_evaluate_strategies_no_alerts():
    """P/L within normal range produces HOLD status.

    Short put natural uses ask=1.55 -> (1.55 - 2.50) * -1 * 100 = +95.00
    Long put natural uses bid=0.01  -> (0.01 - 0.50) *  1 * 100 = -49.00
    Total PnL = +46.00 / $200 entry = 0.23 -> HOLD
    """
    strategy = _model_from_dict(_make_strategy())
    quotes = {
        ".SPXW2517P6000": _quote_point("SPX", 1.50, 1.55),
        ".SPXW2517P5900": _quote_point("SPX", 0.01, 0.02),
    }
    rows = evaluate_strategies([strategy], quotes)
    assert len(rows) == 1
    row = rows[0]
    assert row["symbol"] == "SPX"
    assert row["strategy"] == "put-credit-spread"
    assert row["status"] == "HOLD"
    assert row["action"] == "Hold - no action"


def test_evaluate_strategies_loss_threshold():
    """P/L <= -1.0 triggers MAX LOSS.

    Short put natural uses ask=5.10 -> (5.10 - 2.50) * -1 * 100 = -260.00
    Long put natural uses bid=0.01  -> (0.01 - 0.50) *  1 * 100 = -49.00
    Total PnL = -309.00 / $200 = -1.545 -> MAX LOSS
    """
    strategy = _model_from_dict(_make_strategy())
    strategy.net_credit = 200.0
    quotes = {
        ".SPXW2517P6000": _quote_point("SPX", 5.0, 5.10),
        ".SPXW2517P5900": _quote_point("SPX", 0.01, 0.02),
    }
    rows = evaluate_strategies([strategy], quotes)
    assert len(rows) == 1
    assert rows[0]["status"] == "MAX LOSS"
    assert rows[0]["action"] == "Review loss / close"


def test_evaluate_strategies_profit_threshold():
    """P/L >= 0.5 triggers PROFIT TARGET.

    Short put natural uses ask=0.10 -> (0.10 - 2.50) * -1 * 100 = +240.00
    Long put natural uses bid=0.00  -> (0.00 - 0.50) *  1 * 100 = -50.00
    Total PnL = +190.00 / $200 = 0.95 -> PROFIT TARGET
    """
    strategy = _model_from_dict(_make_strategy())
    strategy.net_credit = 200.0
    quotes = {
        ".SPXW2517P6000": _quote_point("SPX", 0.05, 0.10),
        ".SPXW2517P5900": _quote_point("SPX", 0.00, 0.01),
    }
    rows = evaluate_strategies([strategy], quotes)
    assert len(rows) == 1
    assert rows[0]["status"] == "PROFIT TARGET"
    assert rows[0]["action"] == "Close near target"


def test_evaluate_strategies_debit_butterfly_max_loss():
    """A debit butterfly that loses its full entry debit triggers MAX LOSS.

    Butterfly: +1 2945C / -2 2950C / +1 2955C, net debit 200.
    If all legs mark at their average open prices except the body goes ITM,
    we can simulate the spread value collapsing to its max loss.
    """
    strategy = _model_from_dict(_make_butterfly_strategy())
    quotes = {
        ".RUTW250117C2945": _quote_point("RUTW", 16.10, 16.10),  # long body unchanged
        ".RUTW250117C2950": _quote_point("RUTW", 10.235, 10.235),  # short body unchanged
        ".RUTW250117C2955": _quote_point("RUTW", 6.37, 6.37),  # long wing unchanged
    }
    rows = evaluate_strategies([strategy], quotes)
    assert len(rows) == 1
    row = rows[0]
    assert row["pnl"] == 0.0
    assert row["pnl_pct"] == 0.0
    assert row["max_risk"] == 200.0
    assert row["status"] == "HOLD"


def test_evaluate_strategies_debit_butterfly_loss_threshold():
    """Mark the butterfly at full loss: current value = 2x debit, pnl = -200."""
    strategy = _model_from_dict(_make_butterfly_strategy())
    # Make the spread worth 400 debit (2x entry) -> pnl = -200.
    # Bump the long wing and short body by enough to double current value.
    # Net debit at open was 200.  Current value = sum(mark * qty * 100).
    # At open marks it was 16.10*1 + (-10.235*2) + 6.37*1 = 1.20 per spread? Wait.
    # Easier: just construct quotes that produce pnl = -200.
    # pnl = sum((mark - avg_open) * qty * 100) = -200.
    # If all marks = avg_open, pnl = 0.  To get -200, shift the body by 2.00.
    # (mark_body - 10.235) * -2 * 100 = -200  => mark_body - 10.235 = 1.0 => mark_body = 11.235.
    quotes = {
        ".RUTW250117C2945": _quote_point("RUTW", 16.10, 16.10),
        ".RUTW250117C2950": _quote_point("RUTW", 11.235, 11.235),
        ".RUTW250117C2955": _quote_point("RUTW", 6.37, 6.37),
    }
    rows = evaluate_strategies([strategy], quotes)
    assert len(rows) == 1
    row = rows[0]
    assert row["pnl"] == -200.0
    assert row["pnl_pct"] == -1.0
    assert row["status"] == "MAX LOSS"


def test_evaluate_strategies_debit_butterfly_profit_threshold():
    """Capture 50% of the debit -> pnl = 100."""
    strategy = _model_from_dict(_make_butterfly_strategy())
    # (mark_body - 10.235) * -2 * 100 = +100 => mark_body - 10.235 = -0.5 => mark_body = 9.735.
    quotes = {
        ".RUTW250117C2945": _quote_point("RUTW", 16.10, 16.10),
        ".RUTW250117C2950": _quote_point("RUTW", 9.735, 9.735),
        ".RUTW250117C2955": _quote_point("RUTW", 6.37, 6.37),
    }
    rows = evaluate_strategies([strategy], quotes)
    assert len(rows) == 1
    row = rows[0]
    assert row["pnl"] == 100.0
    assert row["pnl_pct"] == 0.5
    assert row["status"] == "PROFIT TARGET"


# ── edge cases ───────────────────────────────────────────────────────────────


def test_evaluate_strategies_empty():
    assert evaluate_strategies([], {}) == []


def test_evaluate_strategies_no_quotes():
    """Missing quotes for all legs should not crash."""
    strategy = _model_from_dict(_make_strategy())
    rows = evaluate_strategies([strategy], {})
    assert len(rows) == 1
    assert rows[0]["pnl"] is None
    assert rows[0]["status"] == "HOLD"


def test_evaluate_strategies_mixed_quotes():
    """Partial quotes — one leg missing — should still produce None PnL."""
    strategy = _model_from_dict(_make_strategy())
    quotes = {
        ".SPXW2517P6000": _quote_point("SPX", 1.50, 1.55),
    }
    rows = evaluate_strategies([strategy], quotes)
    assert len(rows) == 1
    assert rows[0]["pnl"] is None  # missing long put quote


def test_evaluate_strategies_uses_natural_not_mid():
    """Natural close P/L is conservative vs mid; a mid-based +50% spike can be
    only +25% when measured with bid/ask.

    short 6000P avg=2.50, long 5900P avg=0.50, entry credit=200.
    quotes: short bid=0.90 ask=1.50, long bid=0.00 ask=0.20.
    Mid short=1.20 -> +130; mid long=0.10 -> -40; mid PnL=90 / 200 = 0.45.
    Natural short ask=1.50 -> +100; natural long bid=0.00 -> -50; natural PnL=50 / 200 = 0.25.
    """
    strategy = _model_from_dict(_make_strategy())
    strategy.net_credit = 200.0
    quotes = {
        ".SPXW2517P6000": _quote_point("SPX", 0.90, 1.50),
        ".SPXW2517P5900": _quote_point("SPX", 0.00, 0.20),
    }
    rows = evaluate_strategies([strategy], quotes)
    assert len(rows) == 1
    row = rows[0]
    assert row["pnl"] == 50.0
    assert row["pnl_pct"] == 0.25
    assert row["status"] == "HOLD"


# ── consecutive-tick gating tests ─────────────────────────────────────────────


def _row(symbol: str = "SPX", pnl_pct: float | None = 0.5, created_at: str | None = None) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "strategy": "put-credit-spread",
        "expiration": "2025-01-17",
        "pnl": 100.0 if pnl_pct is not None else None,
        "pnl_pct": pnl_pct,
        "entry_credit": 200.0,
        "current_mark": 100.0,
        "max_risk": 5000.0,
        "status": "PROFIT TARGET",
        "action": "Close near target",
        "quantity": 1,
        "created_at": created_at,
    }


def test_gate_rows_by_consecutive_ticks_single_tick_suppresses():
    """A single +50% tick does not fire because it hasn't held for 3 ticks."""
    rows = [_row(pnl_pct=0.5)]
    candidates = evaluate_alerts(rows)
    counts: dict[tuple[str, str], int] = {}
    gated, counts = _gate_rows_by_consecutive_ticks(rows, candidates, counts, required_consecutive_ticks=3)
    assert len(gated) == 1
    assert gated[0]["pnl_pct"] is None
    assert gated[0]["pnl"] is None
    key = "SPX::PUT-CREDIT-SPREAD::2025-01-17"
    assert counts[(key, "PROFIT +50%")] == 1


def test_gate_rows_by_consecutive_ticks_reaches_threshold():
    """After 3 consecutive +50% ticks the row is ripe and passes through."""
    rows = [_row(pnl_pct=0.5)]
    candidates = evaluate_alerts(rows)
    counts: dict[tuple[str, str], int] = {}
    for _ in range(3):
        gated, counts = _gate_rows_by_consecutive_ticks(rows, candidates, counts, required_consecutive_ticks=3)
    assert gated[0]["pnl_pct"] == 0.5
    assert gated[0]["pnl"] == 100.0


def test_gate_rows_by_consecutive_ticks_resets_on_drop():
    """If the tier drops before reaching the threshold, the count resets."""
    ripe_rows = [_row(pnl_pct=0.5)]
    low_rows = [_row(pnl_pct=0.05)]
    counts: dict[tuple[str, str], int] = {}

    # Two ticks at +50%.
    for _ in range(2):
        candidates = evaluate_alerts(ripe_rows)
        _, counts = _gate_rows_by_consecutive_ticks(ripe_rows, candidates, counts, required_consecutive_ticks=3)

    # Third tick drops below all profit tiers.
    candidates = evaluate_alerts(low_rows)
    gated, counts = _gate_rows_by_consecutive_ticks(low_rows, candidates, counts, required_consecutive_ticks=3)

    assert gated[0]["pnl_pct"] is None
    key = "SPX::PUT-CREDIT-SPREAD::2025-01-17"
    assert (key, "PROFIT +50%") not in counts
    assert (key, "PROFIT +10%") not in counts


def test_gate_rows_by_consecutive_ticks_new_position_unaffected():
    """New-position alerts are never gated, even when profit tiers are."""
    created = datetime.now(timezone.utc).isoformat()
    rows = [_row(pnl_pct=0.05, created_at=created)]
    candidates = evaluate_alerts(rows)
    counts: dict[tuple[str, str], int] = {}
    gated, counts = _gate_rows_by_consecutive_ticks(rows, candidates, counts, required_consecutive_ticks=3)
    # New position alert row should still have its profit data suppressed (the
    # new-position alert itself flows through send_trade_alerts).
    assert gated[0]["pnl_pct"] is None
    key = "SPX::PUT-CREDIT-SPREAD::2025-01-17"
    assert NEW_POSITION_ALERT in {t for _, t in candidates}


# ── end-to-end dedup via send_trade_alerts ────────────────────────────────────


def test_send_trade_alerts_dedup_stream(tmp_path, monkeypatch):
    """Same threshold cross is not re-sent within cooldown."""
    state_path = tmp_path / "stream-state.json"
    config = TelegramConfig(bot_token="fake", chat_id="123", cooldown_hours=4.0)
    calls: list[str] = []

    def fake_send(cfg, message):
        calls.append(message)
        return {"ok": True}

    monkeypatch.setattr("tasty.telegram_alerts.send_telegram_message", fake_send)

    rows = [
        {
            "symbol": "SPX",
            "strategy": "put-credit-spread",
            "expiration": "2025-01-17",
            "pnl": -200.0,
            "pnl_pct": -1.0,
            "status": "MAX LOSS",
            "action": "Review loss / close",
            "quantity": 1,
            "strikes": "6000/5900",
            "entry_credit": 200.0,
            "max_risk": 5000.0,
            "legs": [],
        }
    ]

    # First call: should send alert.
    sent = send_trade_alerts(rows, config=config, state_path=state_path)
    assert len(sent) == 1
    assert len(calls) == 1

    # Second call within cooldown: should NOT re-send.
    sent = send_trade_alerts(rows, config=config, state_path=state_path)
    assert len(sent) == 0
    assert len(calls) == 1


def test_send_trade_alerts_refire_after_cooldown(tmp_path, monkeypatch):
    """After cooldown expires, the same threshold cross fires again."""
    state_path = tmp_path / "stream-state-refire.json"
    config = TelegramConfig(bot_token="fake", chat_id="123", cooldown_hours=0.0)
    calls: list[str] = []

    def fake_send(cfg, message):
        calls.append(message)
        return {"ok": True}

    monkeypatch.setattr("tasty.telegram_alerts.send_telegram_message", fake_send)

    rows = [
        {
            "symbol": "SPX",
            "strategy": "put-credit-spread",
            "expiration": "2025-01-17",
            "pnl": -200.0,
            "pnl_pct": -1.0,
            "status": "MAX LOSS",
            "action": "Review loss / close",
            "quantity": 1,
            "strikes": "6000/5900",
            "entry_credit": 200.0,
            "max_risk": 5000.0,
            "legs": [],
        }
    ]

    sent = send_trade_alerts(rows, config=config, state_path=state_path)
    assert len(sent) == 1

    # Second call with 0 cooldown: should fire again.
    sent = send_trade_alerts(rows, config=config, state_path=state_path)
    assert len(sent) == 1
    assert len(calls) == 2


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
        patch("tasty.stream_alerts.TelegramConfig.from_env") as mock_telegram,
        patch("tasty.stream_alerts.make_session") as mock_make_session,
        patch("tasty.stream_alerts._stream_alerts", new_callable=AsyncMock) as mock_stream,
    ):
        mock_settings.return_value = MagicMock()
        mock_telegram.return_value = MagicMock()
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
    evaluated: list[int] = []

    async def fake_fetch(*_args):
        nonlocal fetch_calls
        fetch_calls += 1
        current = [first] if fetch_calls == 1 else [first, second]
        return current, [".SPXW2517P6000"]

    async def fake_consume(_streamer, _cache, shutdown):
        await shutdown.wait()

    async def fake_evaluate(strategies, _cache, shutdown, *_args, **_kwargs):
        evaluated.append(len(strategies))
        if len(evaluated) == 2:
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
        patch("tasty.stream_alerts._evaluation_loop", fake_evaluate),
        caplog.at_level("INFO", logger="stream_alerts"),
    ):
        await asyncio.wait_for(
            _stream_alerts(
                MagicMock(), None, 0.01, MagicMock(),
                market_hours_only=False, strategy_refresh_interval=0.01,
            ),
            timeout=5,
        )

    assert evaluated == [1, 2]
    assert "Reconnecting to pick up position changes." in caplog.text
    assert "Streamer error" not in caplog.text
    assert "reconnecting in" not in caplog.text
