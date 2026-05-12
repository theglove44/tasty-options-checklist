# AGENTS.md — Tasty Options Scanner

## Project Purpose

Terminal-first Python 3.11 CLI for tastytrade options checklist workflows.

The tool must produce practical scan output:
- realistic trade candidates
- clear PASS/BLOCK reasoning
- visible liquidity/fill-quality checks
- honest quote/greek/data-source status
- simple CLI workflows

This is not a broker/order-entry system. Do not add live order submission without explicit project direction and dedicated safety tests.

## Repo Map

- `tasty_checklist.py` — main CLI, scan logic, risk checks, output formatting, monitor, and journal commands.
- `tasty/` — tastytrade helpers such as watchlist resolution.
- `journal/` — SQLite-backed journal models, database helpers, and stats.
- `tests/test_risk.py` — deterministic tests for risk, scan, monitor, and journal behavior.
- `.env.example` — required environment variables and safe configuration examples.
- `trades.sqlite3` — local journal database; never treat as source logic.

## Setup Commands

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Required Validation Commands

Before handing off any change, run:

```bash
.venv/bin/python -m pytest -q
```

For CLI or scanner-output changes, also run when credentials/network allow:

```bash
.venv/bin/python tasty_checklist.py auth-check
.venv/bin/python tasty_checklist.py scan SPY --width auto
.venv/bin/python tasty_checklist.py monitor
```

For watchlist, liquidity, DXLink, or multi-symbol scan changes, also run:

```bash
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3
```

Do not claim validation passed unless the commands were actually run. If a command cannot run because credentials, market hours, or network access are unavailable, say that explicitly.

After full required checks and tests pass for an improvement, commit the validated change before handing off unless the user explicitly asks not to commit.

## Scanner Output Contract

Every displayed trade candidate must include enough detail to assess execution quality.

Recommended candidates must show:
- symbol
- expiration / DTE
- strategy type
- strikes and option type
- spread width
- estimated credit
- max risk
- short-leg delta when available
- bid/ask spread quality
- liquidity/fill warning or PASS/BLOCK reason
- quote source or degraded-data status when relevant

Do not emit a recommended trade without strikes, expiration, credit, and risk.

## Coding Rules

- Keep the codebase simple and CLI-first.
- Follow the existing direct, functional style in `tasty_checklist.py`.
- Prefer small helpers near related logic over new frameworks or broad abstractions.
- Use Python 3.11+ syntax, 4-space indentation, and type annotations for new public helpers.
- Use `snake_case` for functions, variables, and modules.
- Use `PascalCase` for Pydantic models and enums.
- Keep comments sparse and focused on non-obvious trading or data assumptions.

## Forbidden Actions

Do not:
- commit `.env`, OAuth secrets, account numbers, or personal trading data
- add order submission or broker execution behavior without explicit direction
- fabricate market data, greeks, IVR, volume, open interest, or quotes
- hide DXLink timeouts or quote-source failures
- silently change risk formulas or per-trade risk assumptions
- remove liquidity filters to make more candidates appear
- emit recommendations without actionable trade details
- replace deterministic tests with live-only validation
- introduce new frameworks or heavy abstractions without clear need
- treat `trades.sqlite3` as source logic
- bypass validation commands and imply they passed

## Supplemental Agent Docs

Read these files when the task touches the relevant area:

- `docs/agent/live-data.md` — quote, greek, DXLink, account/session, watchlist, fallback, or missing market data behavior.
- `docs/agent/liquidity-rules.md` — bid/ask quality, fill efficiency, strict liquidity, illiquid legs, or PASS/BLOCK liquidity decisions.
- `docs/agent/output-contract.md` — scanner output, trade detail display, CLI formatting, summaries, or before/after output changes.
- `docs/agent/risk-rules.md` — max risk, trade risk, portfolio risk, position limits, PASS/BLOCK/PASS-BUT-SKINNY thresholds.
- `docs/agent/journal-rules.md` — SQLite journal, sync-journal, stats, trade records, or local trading data.
- `docs/agent/testing-and-validation.md` — required tests, smoke checks, live-check caveats, and handoff validation.
- `docs/agent/dxlink-troubleshooting.md` — DXLink timeout, missing greeks, missing quotes, debug flags, or degraded data behavior.

Supplemental docs must describe only behavior confirmed in code, tests, or current CLI help.
