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
.venv/bin/python tasty_checklist.py scan-watchlist --watchlist "High Options Volume" --max-symbols 10
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM NVDA
.venv/bin/python tasty_checklist.py monitor
.venv/bin/python tasty_checklist.py journal add --symbol SPY --strategy iron-condor --expiration 2026-06-19 --credit 1.25 --risk 375
.venv/bin/python tasty_checklist.py journal close 1 --debit 0.55
.venv/bin/python tasty_checklist.py journal stats
```

## Verification

Run both the deterministic tests and a live smoke scan before pushing changes:

```bash
.venv/bin/python -m pytest -q
.venv/bin/python tasty_checklist.py auth-check
.venv/bin/python tasty_checklist.py scan SPY --width auto
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3
```

Scanner output is a checklist, not an order ticket. Validate liquidity, news,
earnings, assignment risk, and order price manually before trading.
