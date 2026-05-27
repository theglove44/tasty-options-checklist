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
.venv/bin/python tasty_checklist.py journal --open --debug-live-pnl
.venv/bin/python tasty_checklist.py journal-set-exit TRADE_ID --exit-price 0.55
.venv/bin/python tasty_checklist.py stats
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
journal and reconciles missing/closed trades where possible. `journal` displays
stored trades with filters such as `--open`, `--closed`, `--symbol`,
`--strategy`, `--only-winners`, and `--only-losers`. Use `journal-set-exit` to
manually set a closing fill for a stored trade.

## Verification

Run both the deterministic tests and a live smoke scan before pushing changes:

```bash
.venv/bin/python -m pytest -q
.venv/bin/python tasty_checklist.py auth-check
.venv/bin/python tasty_checklist.py scan SPY --width auto
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3
.venv/bin/python tasty_checklist.py monitor
```

Scanner output is a checklist, not an order ticket. Validate liquidity, news,
earnings, assignment risk, and order price manually before trading.
