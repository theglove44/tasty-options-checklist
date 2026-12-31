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
- `sync-journal` fetches account transaction history through `Account.get_history()` to refresh matched index 0DTE dashboard trade details before regenerating the HTML.
- Watchlists use `tasty.watchlists` helpers around tastytrade private/public watchlists.

## Confirmed Market Data Behavior

- DXLink quotes are collected with `DXLinkStreamer` and `tastytrade.dxfeed.Quote`.
- DXLink greeks are collected with `DXLinkStreamer` and `tastytrade.dxfeed.Greeks`.
- `QuotePoint.mid` uses bid/ask midpoint when both are non-negative; otherwise it uses `last`.
- `GreekPoint` stores delta and theta, defaulting missing event values to `0.0`.
- Single-symbol `scan` exits when no greeks are received.
- `scan-watchlist` can mark a symbol `[NO-DATA] no greeks`.
- IVR is `tos-implied-volatility-index-rank` from `GET /market-metrics`, times 100. This is the IV Rank the tastytrade portal shows. The `tw-` rank is a different measure and is never used; a missing `tos-` rank means no IVR. The value can exceed 100.
- Watchlist scans can print `Data quality` with DXLink quote/greek availability.
- `scan-watchlist` opens one shared DXLink streamer for candidate market data during the command run when a real session is available.
- Watchlist candidate market data is stored in an in-memory `MarketDataSnapshotCache` with quote/Greek timestamps and source.
- Watchlist scans use freshness thresholds for candidate data and block stale or missing data from PASS.
- Watchlist scans request Greeks in chunks for the target expiration strike window, then request any missing candidate-leg Greeks and final candidate-leg quotes.

## Do Not

- Do not fabricate quotes, greeks, IVR, volume, open interest, or timestamps.
- Do not claim REST quote/greek fallback is implemented; `verify in code`.
- Do not claim persistent cached market data substitution is implemented; the cache is command-run memory only.
- Do not hide missing greeks or quotes in scanner output.
- Do not replace a larger dashboard transaction cache with a smaller API reconciliation for the same start date; report the refresh failure and preserve the existing cache.

## Validation Commands

- `.venv/bin/python tasty_checklist.py scan SPY --width auto`
- `.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3`
- `.venv/bin/python tasty_checklist.py monitor`
