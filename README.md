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

```bash
.venv/bin/python tasty_checklist.py auth-check
.venv/bin/python tasty_checklist.py watchlists
.venv/bin/python tasty_checklist.py scan SPY --dte-min 20 --dte-max 60 --width auto --target-delta 0.20
.venv/bin/python tasty_checklist.py scan SPY --strategy put-credit-spread --explain
.venv/bin/python tasty_checklist.py scan-watchlist --watchlist "High Options Volume" --max-symbols 10
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM NVDA
.venv/bin/python tasty_checklist.py monitor
.venv/bin/python tasty_checklist.py sync-journal
toc dashboard
toc other-dashboard
.venv/bin/python tasty_checklist.py journal --open --debug-live-pnl
.venv/bin/python tasty_checklist.py journal-set-exit TRADE_ID --exit-price 0.55
.venv/bin/python tasty_checklist.py stats
.venv/bin/python tasty_checklist.py spx-0dte-add --date 2026-06-10 --strategy call-credit-spread --strikes 6000/6010C --pnl 125
.venv/bin/python tasty_checklist.py sync-journal --dashboard-output index-0dte-dashboard.html
.venv/bin/python tasty_checklist.py spx-0dte-dashboard --month 2026-06 --serve --open
```

## Scanner Behavior

`scan` and `scan-watchlist` build defined-risk credit spread and iron condor
candidates, then filter them through portfolio risk, entry credit, liquidity,
live-data, and market-thesis checks.

Useful scanner flags:

- `--width auto` tests 1, 2, 3, and 5 point spreads.
- `--strategy` limits candidate construction to one strategy.
- `--ignore-thesis-filter` shows thesis-conflicting structures instead of
  filtering them out.
- `--strict-liquidity` tightens bid/ask and fill-quality blocking.
- `--require-live-data` prevents fallback/stale data from being actionable.
- `--explain` / `--explain-all` prints market thesis and setup reasoning.
- `--debug-dxlink` prints DXLink subscription diagnostics.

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
history. Use `--index-0dte-backfill-days` to adjust that lookback or set it to
`0` to disable the index 0DTE history pass. The older
`--spx-0dte-backfill-days` flag is still accepted as an alias. Each sync also
updates the persistent browser dashboard at `index-0dte-dashboard.html` by
default. Open that file once and leave it open; the page refreshes itself every
30 seconds after future syncs rewrite it. Use `--dashboard-output PATH` to
choose another file or `--no-dashboard` to skip the dashboard write. `journal`
displays stored trades with filters such as `--open`, `--closed`, `--symbol`,
`--strategy`, `--only-winners`, and `--only-losers`. Use `journal-set-exit` to
manually set a closing fill for a stored trade.

`toc dashboard` is the normal dashboard launcher. It runs `sync-journal` first,
refreshes the tastytrade transaction-detail cache, regenerates the current
index dashboard, and then opens the screenshot-enabled local server. Use
`toc d` as the shortest alias. Optional overrides remain available, for example
`toc dashboard --month 2026-06 --port 8766`.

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
