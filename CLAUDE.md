# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

Terminal-first Python 3.11 CLI for tastytrade options checklist workflows. It authenticates, reads live option chains via DXLink, evaluates defined-risk spread candidates against portfolio guardrails, monitors open positions, and records closed-trade stats in SQLite. It does **not** submit orders.

## Commands

```bash
# Setup
python3.11 -m venv .venv && source .venv/bin/activate && pip install -e ".[dev]"

# Tests (run before every handoff)
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest tests/test_risk.py::TestClassName::test_name -q  # single test

# CLI
.venv/bin/python tasty_checklist.py auth-check
.venv/bin/python tasty_checklist.py scan SPY --width auto
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3
.venv/bin/python tasty_checklist.py monitor
.venv/bin/python tasty_checklist.py journal add --symbol SPY --strategy iron-condor --expiration 2026-06-19 --credit 1.25 --risk 375
.venv/bin/python tasty_checklist.py journal close 1 --debit 0.55
.venv/bin/python tasty_checklist.py journal stats
```

Live CLI smoke checks (require credentials/network):
```bash
.venv/bin/python tasty_checklist.py scan SPY --width auto
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3
.venv/bin/python tasty_checklist.py monitor
```

## Architecture

Everything lives in `tasty_checklist.py` (~5600 lines). There are no separate modules for scan logic, risk, or output — they are functions within this single file. The structure is top-to-bottom:

1. **Models** (lines ~65–550) — Pydantic dataclasses: `Settings`, `StrategyCandidate`, `PortfolioState`, `RiskDecision`, `EntryQuality`, `OpenStrategy`, `MonitorRow`, etc.
2. **Risk & liquidity** (~550–700) — `check_risk`, `entry_quality`, `liquidity_quality`, `fill_efficiency`.
3. **Market data / session** (~715–1200) — `make_session`, DXLink helpers, quote/greek resolution, `MarketDataSnapshotCache`.
4. **Monitor logic** (~1200–1430) — `monitor_status_and_action`, `monitor_row`, `bucket_open_strategies`, `classify_portfolio_health`.
5. **Machine output** (~3748–3950) — `monitor_machine_response`, `scan_machine_response`, `emit_response`. Produces both a JSON payload and a plain-text Telegram-safe string. **OpenClaw output is completely separate from Rich terminal output.**
6. **Scan commands** (~3960–4258) — `scan_watchlist`, `scan` (async).
7. **Journal** (~4258–5200) — all journal CRUD, sync, reconcile-close, stats.
8. **CLI / dispatch** (~5437–5634) — `build_parser`, `dispatch_command`, `main`.

Supporting packages:
- `tasty/` — watchlist resolution via the `tastytrade` SDK.
- `journal/` — SQLite CRUD (`db.py`), `JournalTrade` model (`models.py`), stats aggregation (`stats.py`).
- `tests/test_risk.py` — ~139 deterministic tests covering risk, scan, monitor, journal, and output helpers.

## Supplemental Docs

Read before touching the relevant area:
- `docs/agent/risk-rules.md` — risk thresholds, PASS/BLOCK/PASS-BUT-SKINNY logic, auto-width.
- `docs/agent/liquidity-rules.md` — bid/ask quality, fill efficiency, leg liquidity grading.
- `docs/agent/output-contract.md` — scanner display format, what every candidate must show.
- `docs/agent/live-data.md` — DXLink, quote/greek fallback, missing data handling.
- `docs/agent/journal-rules.md` — SQLite journal, sync, trade record structure.
- `docs/agent/dxlink-troubleshooting.md` — DXLink timeouts, degraded data, debug flags.
- `docs/agent/testing-and-validation.md` — required commands before handoff.

## Key Invariants

- `CONTRACT_MULTIPLIER = 100`. Candidate max risk = `(max_width - credit_mid) * 100 * quantity`.
- Iron condor risk uses one-side width only (not put-width + call-width).
- Auto width tests `[1.0, 2.0, 3.0, 5.0]`; selects widest candidate that passes per-trade risk.
- `entry_quality` blocks below `0.10` credit/width; PASS-BUT-SKINNY below `0.15`.
- `pnl_text` format: `+$38 (+34%)` — sign prefix, dollar, comma-separated, no decimals, pct in parens.
- Monitor severities: EXPIRY / EXPIRY RISK / DEFEND / TAKE PROFIT / REVIEW → urgent; WATCH → watch; HOLD → normal.
- `monitor_machine_response` returns `(json_payload, telegram_text)` — never conflate the two outputs.
- `trades.sqlite3` is local runtime data; never treat it as source logic.

## Coding Style

- Python 3.11+, 4-space indent, type annotations on new public helpers.
- `snake_case` for functions/variables/modules; `PascalCase` for Pydantic models and enums.
- Sparse comments — only for non-obvious trading or data assumptions.
- No new frameworks or heavy abstractions without clear need; prefer small helpers near related logic.
- Do not add order submission. Do not fabricate market data. Do not remove liquidity filters.
