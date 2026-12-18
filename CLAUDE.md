# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

Terminal-first Python 3.11 CLI for tastytrade options checklist workflows. It authenticates, reads live option chains via DXLink, evaluates defined-risk spread candidates against portfolio guardrails, monitors open positions, and records closed-trade stats in SQLite. It does **not** submit orders.

## Where It Runs

This project runs and is developed on the always-on `hivemind` Linux host. Its systemd user services are `tasty-options-checklist-dashboard` (8765), `tasty-options-checklist-other-dashboard` (8766) and `toc-alert-stream`. Live data is in `~/Private/ProjectsData/trading/tasty-options-checklist` (`TOC_PRIVATE_DATA_ROOT`). The MacBook's launchd dashboards are disabled, and its checkout and journal are a stale fallback. Do not run journal-writing commands there.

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
.venv/bin/python tasty_checklist.py sync-journal
.venv/bin/python tasty_checklist.py journal --open --show-ids
.venv/bin/python tasty_checklist.py journal-set-exit TRADE_ID --exit-price 0.55
.venv/bin/python tasty_checklist.py stats
```

Live CLI smoke checks (require credentials/network):
```bash
.venv/bin/python tasty_checklist.py scan SPY --width auto
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3
.venv/bin/python tasty_checklist.py monitor
```

`scripts/validate_stage_commit_push.sh` exists to run pytest, then stage/commit/push in one step (`-m "message"` to commit, `--check-only` to just validate, `--no-push` to skip the push). It is a convenience wrapper, not a substitute for confirming tests actually passed.

## Standing Delivery Workflow

- **Small-slice PRs:** Break larger features or refactors into small, manageable slices and open a dedicated PR for each slice on its own branch.
- **Test before commit and push:** Every slice must pass `.venv/bin/python -m pytest -q` before committing and pushing. If an area lacks adequate test coverage, build and include deterministic tests in the slice.
- **Browser checks for visual changes:** Any change affecting rendered HTML/CSS/JS or dashboard UI must also be verified in a real browser (layout, interactivity, and zero console/page errors) before committing and pushing. See `docs/agent/testing-and-validation.md`.
- **PR merges (`Neon Merge`):** When merging a PR, verify the diff and tests, squash-merge, delete the branch, and leave a merge message (both squash commit message and PR comment) starting with `Neon Merge` so the merge history clearly shows what happened.

## Architecture

Everything core lives in `tasty_checklist.py` (10,000+ lines and growing — do not trust remembered line numbers, including any older ones cached in your own context). There are no separate modules for scan logic, risk, or output within the CLI itself — they are functions within this single file, laid out top-to-bottom in roughly this order: models, risk & liquidity, market data / session, monitor logic, machine output, scan commands, journal CRUD, history/lifecycle import, then CLI dispatch at the bottom.

Line numbers drift constantly as this file grows — **navigate by symbol, not by line number.** Use:
```bash
grep -n "^class \|^def \|^async def " tasty_checklist.py
grep -n "class StrategyCandidate\|def check_risk\|def monitor_row" tasty_checklist.py
```
Key symbols to search for: `Settings`, `StrategyCandidate`, `PortfolioState`, `RiskDecision`, `EntryQuality`, `OpenStrategy`, `MonitorRow`, `check_risk`, `entry_quality`, `liquidity_quality`, `fill_efficiency`, `make_session`, `MarketDataSnapshotCache`, `monitor_status_and_action`, `monitor_row`, `bucket_open_strategies`, `classify_portfolio_health`, `monitor_machine_response`, `scan_machine_response`, `emit_response` (machine output produces both a JSON payload and a plain-text Telegram-safe string — **this output path is completely separate from Rich terminal output**), `scan_watchlist`, `scan`, `build_parser`, `dispatch_command`, `main`.

Supporting packages:
- `tasty/` — `watchlists.py` (watchlist resolution via the `tastytrade` SDK), `history.py` and `history_normalization.py` (transaction history import and fill normalization), `dashboard_server.py` and `dashboard_transactions.py` (local dashboard server and transaction views).
- `journal/` — SQLite CRUD (`db.py`), `JournalTrade` model (`models.py`), stats aggregation (`stats.py`), and the history import lifecycle pipeline: `history_lifecycle_preview.py`, `history_lifecycle_matches_preview.py`, `history_journal_audit.py`, `history_journal_repair_preview.py`, `history_journal_apply.py`. This pipeline is documented stage-by-stage in `docs/history_import_stage1_findings.md` through `docs/history_import_stage8_manual_apply.md` — read the relevant stage doc before touching import/lifecycle/audit/repair code.
- `tests/` — deterministic tests. `test_risk.py` covers risk, scan, monitor, journal and output helpers; the other files cover history import/lifecycle/audit/repair, dashboards, alerts, other trades and trade marks (run `pytest -q --collect-only -q | tail -1` for the current count rather than trusting a remembered number).

## Supplemental Docs

Read before touching the relevant area:
- `docs/agent/risk-rules.md` — risk thresholds, PASS/BLOCK/PASS-BUT-SKINNY logic, auto-width.
- `docs/agent/liquidity-rules.md` — bid/ask quality, fill efficiency, leg liquidity grading.
- `docs/agent/output-contract.md` — scanner display format, what every candidate must show.
- `docs/agent/live-data.md` — DXLink, quote/greek fallback, missing data handling.
- `docs/agent/journal-rules.md` — SQLite journal, sync, trade record structure.
- `docs/agent/dxlink-troubleshooting.md` — DXLink timeouts, degraded data, debug flags.
- `docs/agent/testing-and-validation.md` — required commands before handoff.
- `docs/claude_config_audit.md` — December 2026 audit of this project's Claude Code instructions: what was fixed and what's still open.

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
- Do not add order submission or live trading. Do not fabricate market data. Do not remove liquidity filters.
