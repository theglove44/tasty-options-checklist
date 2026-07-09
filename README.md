# tasty-options-checklist

Small terminal-first Python app for retail options premium selling checks.

It does not submit orders. It authenticates, reads live tastytrade option chains,
uses DXLink quote/greek events, prints mechanically valid defined-risk candidates,
checks portfolio guardrails, monitors manually journaled open trades, and records
closed trade stats in SQLite.

## Setup

```bash
cd tasty-options-checklist
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Fill in `.env` with your tastytrade OAuth `client_secret` and personal grant
`refresh_token`.

## CLI

Most commands can be run directly through the project script:

```bash
.venv/bin/python tasty_checklist.py auth-check
.venv/bin/python tasty_checklist.py watchlists
.venv/bin/python tasty_checklist.py scan SPY --dte-min 20 --dte-max 60 --width auto --target-delta 0.20
.venv/bin/python tasty_checklist.py scan SPY --strategy put-credit-spread --explain
.venv/bin/python tasty_checklist.py ticket SPY --width auto
.venv/bin/python tasty_checklist.py scan-watchlist --watchlist "High Options Volume" --max-symbols 10
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM NVDA
.venv/bin/python tasty_checklist.py monitor
.venv/bin/python tasty_checklist.py sync-journal
.venv/bin/python tasty_checklist.py journal --open --debug-live-pnl
.venv/bin/python tasty_checklist.py journal --show-ids
.venv/bin/python tasty_checklist.py journal-set-exit TRADE_ID --exit-price 0.55
.venv/bin/python tasty_checklist.py journal-add-adjustment TRADE_ID --realised-pnl -25.00 --notes "rolled short call"
.venv/bin/python tasty_checklist.py journal-set-adjustment-pnl EVENT_ID --realised-pnl -25.00
.venv/bin/python tasty_checklist.py stats
.venv/bin/python tasty_checklist.py spx-0dte-add --date 2026-06-10 --strategy call-credit-spread --strikes 6000/6010C --pnl 125
.venv/bin/python tasty_checklist.py sync-journal --dashboard-output index-0dte-dashboard.html
.venv/bin/python tasty_checklist.py spx-0dte-dashboard --month 2026-06 --serve --open
.venv/bin/python tasty_checklist.py other-trades-dashboard --month 2026-06 --serve --open
```

On this workstation, `/Users/office/bin/toc` is a convenience wrapper around
`tasty_checklist.py`. It provides shortcuts such as:

```bash
toc dashboard
toc d
toc other-dashboard
toc other
toc sync
toc m
toc high
toc chris
```

## Scanner Behavior

`scan` and `scan-watchlist` build defined-risk credit spread and iron condor
candidates, then filter them through portfolio risk, entry credit, liquidity,
live-data, and market-thesis checks.

Useful scanner flags:

- `--width auto` tests 1, 2, 3, and 5 point spreads.
- `--strategy` limits candidate construction to one strategy.
- `--expiration-cycle monthly|weekly|any` controls which expiration cycle is
  eligible for the target DTE window.
- `--ignore-thesis-filter` shows thesis-conflicting structures instead of
  filtering them out.
- `--strict-liquidity` tightens bid/ask and fill-quality blocking.
- `--require-live-data` prevents fallback/stale data from being actionable.
- `--allow-fallback-actionable` permits fallback data to remain actionable when
  you explicitly choose that degraded mode.
- `--explain` / `--explain-all` prints market thesis and setup reasoning.
- `--debug-dxlink` prints DXLink subscription diagnostics.
- `--json` and `--telegram` switch scanner output away from the default rich
  terminal panels.

Watchlist scans pre-filter symbols by IVR unless `--include-no-ivr` is used.
The `Next` panel includes scan context metadata: watchlist/manual-symbol name,
total symbols scanned, timestamp, IVR/thesis/liquidity skip counts, best setup
status, and why the best setup is actionable or non-actionable.

## Journal and Monitor

`monitor` reads live positions, groups option legs into strategies, shows
portfolio risk, and flags expiry, defense, profit-taking, and review cases.
Use `--include-legs`, `--only-alerts`, or `--debug-live-pnl` when needed.

`sync-journal` imports currently open grouped strategies into the local SQLite
journal, reconciles missing/closed trades where possible, and backfills recent
closed SPX/SPXW and RUT/RUTW 0DTE defined-risk spreads from filled account
history. It can store credit spreads, iron condors, single-leg long and short
options, and unknown complex option groups for review instead of inventing risk
or P/L. Use `--index-0dte-backfill-days` to adjust the index 0DTE lookback or
set it to `0` to disable that pass. The older `--spx-0dte-backfill-days` flag
is still accepted as an alias.

Each sync updates the persistent browser dashboard at
`index-0dte-dashboard.html` by default. Open that file once and leave it open;
the page refreshes itself every 30 seconds after future syncs rewrite it. Use
`--dashboard-output PATH` to choose another file, `--no-dashboard` to skip the
dashboard write, `--dashboard-transactions-start YYYY-MM-DD` to control the
transaction-detail API start date, or `--no-dashboard-transactions-api` to
regenerate from the existing local cache. Use `--other-history-backfill-days N`
and `--other-dashboard-output PATH` when you also want `sync-journal` to update
the all-other-trades dashboard.

`journal` displays stored trades with filters such as `--open`, `--closed`,
`--symbol`, `--strategy`, `--days`, `--account`, `--only-winners`, and
`--only-losers`. Use `--show-ids` before manual repair commands. Use
`journal-set-exit` to manually set a closing fill for a stored trade, and use
`journal-add-adjustment` plus `journal-set-adjustment-pnl` when an adjusted
lifecycle needs a manual realised-P/L repair.

`toc dashboard` is the normal dashboard launcher. It runs `sync-journal` first,
refreshes the tastytrade transaction-detail cache, regenerates the current
index dashboard, and then opens the screenshot-enabled local server. The local
wrapper also accepts `toc d` as the shortest alias. Optional overrides remain
available, for example `toc dashboard --month 2026-06 --port 8766`.

`toc other-dashboard` (or `toc other`) syncs the journal, pulls up to one year of
account history by default, safely reconstructs closed option trades whose fills
can be matched, and opens `other-trades-dashboard.html`. This separate dashboard
includes every journaled symbol except the SPX/SPXW, XSP/XSPW, and RUT/RUTW
families. It shows all-time performance metrics, a monthly trade calendar, and a
12-month annual overview with one colour-coded net P/L figure per month. Clicking
a month opens its detailed calendar. The filterable history table includes DTE,
opening price, risk, realised P/L, return, premium capture, and P/L source. It
serves the dashboard on localhost so the
previous/next month links regenerate the calendar. Use `--history-days N` to
change the backfill window, `--port N` to change port 8766, or `--no-serve` to
write a static file without interactive month navigation.

`spx-0dte-dashboard` can also write a standalone dated HTML month calendar for
index 0DTE journal rows. The default `INDEX` view includes `SPX`/`SPXW` and
`RUT`/`RUTW`; use `--symbol SPX` or `--symbol RUT` for one index. Each day shows
the day net realised P/L plus compact per-trade P/L values with the index label,
and the final box in each week row shows that week's net realised P/L. Rows with
unknown realised P/L stay visible but are not added to daily, weekly, or monthly
totals.

Run the dashboard with `--serve --open` to attach screenshots. Clicking a
calendar trade or the `View card` button in Trade details opens a trade card
with the index, date, entry credit, close cost, result, and screenshot. Images
are saved locally in the ignored `index-0dte-trade-images/` directory and remain
linked when `sync-journal` regenerates the dashboard. The upload server binds to
`127.0.0.1` only; press Ctrl+C in the terminal to stop it. The calendar header
shows the selected month and provides previous, next, and current-month links.
If the default port is already occupied, stop the earlier dashboard terminal or
start this one with another port, for example `--port 8766`.

Use `spx-0dte-add` when a trade needs to be entered manually. It writes an
SPX-only 0DTE journal row with the trade date as expiration, so it appears on
the dashboard immediately. For automatic capture, run `sync-journal`; the
dashboard will include synced SPX/SPXW and RUT/RUTW rows once they have
`dte_at_entry = 0` and known or unresolved realised P/L.

## Historical Account Repair

The history commands are a guarded, staged pipeline for importing account
history without mutating journal rows until the final explicit apply step:

```bash
.venv/bin/python tasty_checklist.py history-import --start-date 2026-01-01 --end-date 2026-06-30
.venv/bin/python tasty_checklist.py history-raw --limit 20
.venv/bin/python tasty_checklist.py history-normalize --all
.venv/bin/python tasty_checklist.py history-fills --limit 50
.venv/bin/python tasty_checklist.py history-lifecycles-preview --underlying SPY
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --underlying SPY
.venv/bin/python tasty_checklist.py history-journal-audit --underlying SPY
.venv/bin/python tasty_checklist.py history-journal-repair-preview --underlying SPY
.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id SUG-A1B2C3D4E5F6
.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id SUG-A1B2C3D4E5F6 --confirm
```

`history-import` stores raw tastytrade account-history payloads only.
`history-normalize`, `history-fills`, lifecycle previews, journal audit, and
repair preview are read-only audit stages. `history-journal-apply` dry-runs by
default and only creates one guarded high-confidence journal candidate when
`--confirm` is supplied.

## Verification

Run both the deterministic tests and a live smoke scan before pushing changes:

```bash
.venv/bin/python -m pytest -q
.venv/bin/python tasty_checklist.py auth-check
.venv/bin/python tasty_checklist.py scan SPY --width auto
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3
.venv/bin/python tasty_checklist.py monitor
```

For the repeatable status, validation, staging, review, commit, and push workflow:

```bash
scripts/validate_stage_commit_push.sh -m "Describe the validated change"
```

The script runs the repository test suite before staging, prints the unstaged and
staged file summaries, avoids empty commits, and pushes the current branch to
`origin`. Use `--check-only` to stop after status, diff, and tests, or
`--no-push` to commit without pushing.

Scanner output is a checklist, not an order ticket. Validate liquidity, news,
earnings, assignment risk, and order price manually before trading.
