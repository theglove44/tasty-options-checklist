# Live Data

## Read this when

- Changing quote, greek, account, session, option-chain, or watchlist code.
- Changing missing-market-data behavior or user-facing data status text.
- Working on scan, scan-watchlist, monitor, sync-journal, or journal live P/L.

## Documentation Boundary

Only document behavior confirmed in code, tests, or current CLI help.
If behavior is uncertain, mark it as `verify in code`.
Do not describe planned or desired behavior as current behavior.

## Confirmed Sources

- Credentials are read from `.env` via `Settings.from_env()`.
- Required auth variables:
  - `TASTYTRADE_CLIENT_SECRET`
  - `TASTYTRADE_REFRESH_TOKEN`
- Optional account selector:
  - `TASTY_ACCOUNT_NUMBER`
  - CLI `--account` on relevant commands
- Sessions are created with `tastytrade.Session`.
- Option chains come from `tastytrade.instruments.get_option_chain`.
- Account balances and positions come from tastytrade account SDK calls.
- Watchlists use `tasty.watchlists` helpers around tastytrade private/public watchlists.

## Confirmed Market Data Behavior

- DXLink quotes are collected with `DXLinkStreamer` and `tastytrade.dxfeed.Quote`.
- DXLink greeks are collected with `DXLinkStreamer` and `tastytrade.dxfeed.Greeks`.
- `QuotePoint.mid` uses bid/ask midpoint when both are non-negative; otherwise it uses `last`.
- `GreekPoint` stores delta and theta, defaulting missing event values to `0.0`.
- Single-symbol `scan` exits when no greeks are received.
- `scan-watchlist` can mark a symbol `[NO-DATA] no greeks`.
- Watchlist scans can print `Data quality` with DXLink quote/greek availability.

## Do Not

- Do not fabricate quotes, greeks, IVR, volume, open interest, or timestamps.
- Do not claim REST quote/greek fallback is implemented; `verify in code`.
- Do not claim cached market data substitution is implemented; `verify in code`.
- Do not document quote freshness or timestamp rules as implemented; `verify in code`.
- Do not hide missing greeks or quotes in scanner output.

## Validation Commands

- `.venv/bin/python tasty_checklist.py scan SPY --width auto`
- `.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3`
- `.venv/bin/python tasty_checklist.py monitor`
