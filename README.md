# Tasty Options Checklist

A terminal-first assistant for scanning premium-selling option setups, checking
portfolio guardrails, monitoring open trades, and turning your tastytrade
history into local dashboards.

It is deliberately **not** an order-entry system. It helps you decide what is
worth reviewing; it does not submit trades.

![Tasty Options Checklist workflow](docs/assets/readme-workflow.svg)

> Screenshots below use sample/redacted trade data. They are meant to show the
> shape of the workflow without exposing real account history.

## What It Helps With

- Find defined-risk candidates such as put credit spreads, call credit spreads,
  and iron condors.
- See why a setup is a `PASS`, `PASS-BUT-SKINNY`, `PORT-BLOCK`, `SETUP-BLOCK`,
  or `NO-TRADE`.
- Check entry quality with credit, max risk, short-leg delta, bid/ask spread,
  fill quality, and quote/Greek data status.
- Monitor open positions for profit-taking, expiry risk, threatened strikes,
  and review cases.
- Sync live positions and account history into a local SQLite journal.
- Open browser dashboards for index 0DTE trades and all other option trades.
- Repair historical journal gaps through a staged, read-only audit pipeline
  before any explicit apply step.

## A Quick Look

### Scanner Output

The scanner is designed to answer a practical question: "Is this setup worth
reviewing right now, and what would block it?"

![Example scan output](docs/assets/readme-scan-terminal.svg)

### Dashboard View

The dashboards give you the visual layer: monthly calendars, trade detail cards,
history tables, P/L summaries, and screenshots attached to individual trades.

![Example dashboard view](docs/assets/readme-dashboard.svg)

## Quick Start

```bash
cd tasty-options-checklist
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

Edit `.env` with your tastytrade OAuth values:

```bash
TASTYTRADE_CLIENT_SECRET=...
TASTYTRADE_REFRESH_TOKEN=...
TASTYTRADE_IS_TEST=false
```

Then check the connection:

```bash
.venv/bin/python tasty_checklist.py auth-check
.venv/bin/python tasty_checklist.py watchlists
```

## The Daily Workflow

Most day-to-day use is only a few commands.

```bash
# Scan one symbol.
.venv/bin/python tasty_checklist.py scan SPY --width auto

# Scan a saved tastytrade watchlist.
.venv/bin/python tasty_checklist.py scan-watchlist --watchlist "High Options Volume" --max-symbols 10

# Review open positions and alerts.
.venv/bin/python tasty_checklist.py monitor

# Sync positions/history into the local journal.
.venv/bin/python tasty_checklist.py sync-journal

# Open the index 0DTE dashboard.
.venv/bin/python tasty_checklist.py dashboard

# Open the all-other-trades dashboard.
.venv/bin/python tasty_checklist.py other-dashboard
```

On this workstation, `/Users/office/bin/toc` is a convenience wrapper around the
project script. It gives you shorter commands:

```bash
toc scan SPY
toc high
toc monitor
toc sync
toc dashboard
toc d
toc other
```

## Common Tasks

### Scan One Ticker

```bash
.venv/bin/python tasty_checklist.py scan SPY --dte-min 20 --dte-max 60 --width auto --target-delta 0.20
```

Useful flags:

- `--strategy put-credit-spread` limits the scan to one structure.
- `--expiration-cycle monthly|weekly|any` controls eligible expirations.
- `--strict-liquidity` tightens bid/ask and fill-quality blocking.
- `--require-live-data` blocks fallback or stale data from being actionable.
- `--explain` shows the market thesis and setup reasoning.
- `--debug-dxlink` prints quote/Greek subscription diagnostics.

### Scan A Watchlist

```bash
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM NVDA
.venv/bin/python tasty_checklist.py scan-watchlist --watchlist "High Options Volume" --max-symbols 10
```

Watchlist scans pre-filter by IVR unless you pass `--include-no-ivr`. The final
`Next` panel summarizes what was scanned, what was skipped, and why the best
setup is or is not actionable.

### Monitor Open Positions

```bash
.venv/bin/python tasty_checklist.py monitor
.venv/bin/python tasty_checklist.py monitor --include-legs
.venv/bin/python tasty_checklist.py monitor --only-alerts
```

Use this when you want to see grouped strategies, live P/L context, portfolio
risk, threatened strikes, expiry risk, and profit-taking alerts.

To record live marks for open trades during market hours, run the mark stream
(on the Linux host it runs as the `toc-alert-stream` user service). It sends no
alerts:

```bash
.venv/bin/python tasty_checklist.py alert-stream --strategy-refresh-interval 60
```

Every refresh interval it re-reads open positions from the broker. If a
position was opened, closed, or resized, it reconnects to stream the new set.
It also records the IV rank for each newly opened position. `sync-journal`
copies that reading to the trade as its entry IV rank, including trades that
were opened and closed between syncs.

### Keep The Journal Current

```bash
.venv/bin/python tasty_checklist.py sync-journal
.venv/bin/python tasty_checklist.py journal --open --show-ids
.venv/bin/python tasty_checklist.py stats
```

`sync-journal` imports open grouped strategies and reconciles missing or closed
trades where the source data supports it. It stores review-only rows when a
position cannot be safely classified instead of inventing risk or P/L.

Manual repair helpers:

```bash
.venv/bin/python tasty_checklist.py journal-set-exit TRADE_ID --exit-price 0.55
.venv/bin/python tasty_checklist.py journal-add-adjustment TRADE_ID --realised-pnl -25.00 --notes "rolled short call"
.venv/bin/python tasty_checklist.py journal-set-adjustment-pnl EVENT_ID --realised-pnl -25.00
```

### Use The Dashboards

```bash
.venv/bin/python tasty_checklist.py dashboard
.venv/bin/python tasty_checklist.py other-dashboard
```

`dashboard` syncs first, refreshes the transaction-detail cache, regenerates the
index 0DTE dashboard, and opens a view that can attach screenshots to trade
cards. When Tailscale is running, the one-command dashboards bind to this
device's Tailnet IP so they are available on your other Tailnet devices.

For a dashboard that starts automatically at macOS login and needs no terminal:

```bash
./scripts/install_dashboard_service.sh
```

The installer creates two services: the index dashboard on port `8765` and the
all-other-trades dashboard on port `8766`. Both start quietly from the local
journal. Open `http://127.0.0.1:8765/` or `http://127.0.0.1:8766/` on this Mac,
or use this Mac's LAN/Tailnet address from a trusted device. Each served page
has **Sync journal**; it rebuilds the current dashboard in the background and
reloads the current month, view, and filters after success. A failed sync keeps
the previous page available. Use `--other-port PORT` to change port `8766`, or
`--dry-run` to validate both rendered services without changing files or
launchctl state.

On Linux (the always-on `hivemind` host), use the systemd equivalent. It takes
the same options and gives the services write access to the `TOC_PRIVATE_DATA_ROOT`
folder named in `.env`:

```bash
./scripts/install_dashboard_service_linux.sh
journalctl --user -u tasty-options-checklist-dashboard -u tasty-options-checklist-other-dashboard
```

The persistent service listens on all Mac network interfaces by default. This
allows both LAN and Tailnet access. Every dashboard server also refuses
connections unless they come from this Mac, a private LAN address (`10.x`,
`172.16-31.x`, `192.168.x`) or a Tailscale address (`100.64.0.0/10`), so a
public address is dropped even if a router forwards the port. Anyone on the
LAN or Tailnet can still view the dashboard and press its sync button. Use
`./scripts/install_dashboard_service.sh --host tailscale` to bind only to the
active Tailscale address, or `--host 127.0.0.1` for this Mac only.

Maintenance commands:

```bash
launchctl kickstart -k gui/$(id -u)/local.tasty-options-checklist.dashboard
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/local.tasty-options-checklist.dashboard.plist
launchctl kickstart -k gui/$(id -u)/local.tasty-options-checklist.other-dashboard
launchctl bootout gui/$(id -u) ~/Library/LaunchAgents/local.tasty-options-checklist.other-dashboard.plist
```

`other-dashboard` syncs first, backfills up to one year of safely matched
non-index option history by default, and serves the interactive Trade Lab
workspace on `/` (with `/workspace` kept as an alias). That view shows every
journaled trade except same-day two-leg `SPX`/`RUT` credit spreads, which have
their own dashboard, so XSP and other index trades appear there. It separates
realised close-date performance from open exposure across `Overview`, `Exits &
Returns`, `Explore`, `Risk & Account`, `Simulate`, `Reports`, `Journal`, and
`Calendar`, compares Gross P/L against verified after-cost fees, and builds
printable HTML/Markdown reports (including an additive account-NLV scenario
only when one account has a verified broker NLV snapshot, without treating
deposits or withdrawals as trade P/L). Using `--no-serve` writes a standalone
static HTML summary (`Calendar`, `Close-month view`, and `Trade history`) to
`--output`.

Import closed stock-option history from a downloaded tastytrade transaction CSV
without contacting the API:

```bash
.venv/bin/python tasty_checklist.py other-trades-dashboard --transactions-csv /path/to/transactions.csv
```

Dashboard tips:

- Use `--month YYYY-MM` to open a specific month.
- Use `--port N` if another dashboard is already running.
- Open the printed `http://100.x.y.z:PORT/` address on another Tailnet device,
  such as an iPhone with Tailscale connected.
- Use `--host 127.0.0.1` to restrict a one-command dashboard to localhost, or
  `--host ADDRESS` to choose a specific interface.
- Use `--no-serve` on `other-dashboard` when you only want to write the HTML.
- Attached screenshots are stored in ignored local image directories and are
  not committed to the repo.

### Add A Manual Index 0DTE Trade

```bash
.venv/bin/python tasty_checklist.py spx-0dte-add --date 2026-06-10 --strategy call-credit-spread --strikes 6000/6010C --pnl 125
```

This creates an SPX 0DTE journal row with expiration set to the trade date so it
appears on the dashboard immediately.

## Historical Account Repair

History repair is intentionally staged. You can inspect each step before any
journal row is created.

![Historical repair pipeline](docs/assets/readme-history-pipeline.svg)

```bash
.venv/bin/python tasty_checklist.py history-import --start-date 2026-01-01 --end-date 2026-06-30
.venv/bin/python tasty_checklist.py history-raw --limit 20
.venv/bin/python tasty_checklist.py history-normalize --all
.venv/bin/python tasty_checklist.py history-fills --limit 50
.venv/bin/python tasty_checklist.py history-lifecycles-preview --underlying SPY
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --underlying SPY
.venv/bin/python tasty_checklist.py history-journal-audit --underlying SPY
.venv/bin/python tasty_checklist.py history-journal-repair-preview --underlying SPY
```

The final apply command is dry-run by default:

```bash
.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id SUG-A1B2C3D4E5F6
.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id SUG-A1B2C3D4E5F6 --confirm
```

Only `--confirm` can create a guarded high-confidence journal candidate.

## Command Cheat Sheet

| Goal | Command |
| --- | --- |
| Verify tastytrade access | `.venv/bin/python tasty_checklist.py auth-check` |
| List watchlists | `.venv/bin/python tasty_checklist.py watchlists` |
| Scan one symbol | `.venv/bin/python tasty_checklist.py scan SPY --width auto` |
| Compact ticket output | `.venv/bin/python tasty_checklist.py ticket SPY --width auto` |
| Scan several symbols | `.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM` |
| Monitor open positions | `.venv/bin/python tasty_checklist.py monitor` |
| Sync journal | `.venv/bin/python tasty_checklist.py sync-journal` |
| Show journal IDs | `.venv/bin/python tasty_checklist.py journal --show-ids` |
| Show stats | `.venv/bin/python tasty_checklist.py stats` |
| Open index dashboard | `.venv/bin/python tasty_checklist.py dashboard` |
| Install persistent dashboard | `./scripts/install_dashboard_service.sh` |
| Install persistent dashboard (Linux) | `./scripts/install_dashboard_service_linux.sh` |
| Open non-index dashboard | `.venv/bin/python tasty_checklist.py other-dashboard` |

## Safety Notes

- The tool never submits orders.
- It does not fabricate market data, greeks, IVR, fills, exits, or realised P/L.
- Degraded quote/Greek data is shown as degraded instead of hidden.
- Recommended candidates must include actionable trade details: strikes,
  expiration, credit, risk, delta when available, and liquidity/fill status.
- Always validate liquidity, news, earnings, assignment risk, and order price
  manually before trading.

## Development And Validation

Run deterministic tests before pushing changes:

```bash
.venv/bin/python -m pytest -q
```

For CLI or scanner-output changes, also run live smoke checks when credentials,
network, and market-data conditions allow:

```bash
.venv/bin/python tasty_checklist.py auth-check
.venv/bin/python tasty_checklist.py scan SPY --width auto
.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3
.venv/bin/python tasty_checklist.py monitor
```

For the repeatable status, validation, staging, review, commit, and push
workflow:

```bash
scripts/validate_stage_commit_push.sh -m "Describe the validated change"
```
