# DXLink Troubleshooting

## Read this when

- Debugging DXLink timeouts, missing greeks, missing quotes, or degraded data output.
- Changing quote or greek timeout flags.
- Changing debug output for scan-watchlist, monitor, or live P/L checks.

## Documentation Boundary

Only document behavior confirmed in code, tests, or current CLI help.
If behavior is uncertain, mark it as `verify in code`.
Do not describe planned or desired behavior as current behavior.

## Confirmed Collection Flow

- Quotes use `DXLinkStreamer` with `tastytrade.dxfeed.Quote`.
- Greeks use `DXLinkStreamer` with `tastytrade.dxfeed.Greeks`.
- Collection loops until all requested symbols are received or the timeout expires.
- Inner event reads use `asyncio.wait_for(..., timeout=0.75)`.
- Partial or missing DXLink data can mark quotes or greeks unavailable when `MarketDataStatus` is supplied.
- `scan-watchlist` uses one shared DXLink streamer for scanner candidate data when a real tastytrade session is available.
- Watchlist DXLink subscriptions are chunked. Defaults are 50 symbols per chunk and 25 symbols per retry chunk.
- Watchlist scanner data is cached for the command run and checked for freshness before candidates can PASS.

## Confirmed Timeout Flags

- `scan`:
  - `--greeks-timeout`, default `8`
  - `--quote-timeout`, default `5`
- `scan-watchlist`:
  - `--greeks-timeout`, default `6`
  - `--quote-timeout`, default `4`
- `monitor`:
  - `--quote-timeout`, default `6`

## Confirmed Debug Behavior

- `scan-watchlist --debug` enables raw `MarketDataStatus` debug lines.
- `scan-watchlist --debug-dxlink` shows shared streamer, requested/received/missing counts, chunk attempts, and sample subscription symbols.
- `monitor --debug` shows exception details for position lookup failures.
- `monitor --debug-live-pnl` prints per-leg quote and P/L debug details.
- `journal --debug-live-pnl` prints live P/L debug details for matching open trades.
- Non-debug data-quality output intentionally hides raw exception text.

## Troubleshooting Commands

- `.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3 --debug`
- `.venv/bin/python tasty_checklist.py monitor --debug --debug-live-pnl`
- `.venv/bin/python tasty_checklist.py journal --open --debug-live-pnl`

## Do Not

- Do not document daemon or cross-command market-data caching as implemented.
- Do not document REST recovery as implemented; `verify in code`.
- Do not hide DXLink timeout or missing-data failures.
