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
python tasty_checklist.py auth-check
python tasty_checklist.py scan SPY --dte-min 20 --dte-max 60 --width 5 --target-delta 0.20
python tasty_checklist.py monitor
python tasty_checklist.py journal add --symbol SPY --strategy iron-condor --expiration 2026-06-19 --credit 1.25 --risk 375
python tasty_checklist.py journal close 1 --debit 0.55
python tasty_checklist.py journal stats
```

Scanner output is a checklist, not an order ticket. Validate liquidity, news,
earnings, assignment risk, and order price manually before trading.

