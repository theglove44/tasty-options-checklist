# Output Contract

## Read this when

- Changing scanner, watchlist, monitor, journal, or stats output.
- Changing candidate display fields, status labels, summaries, panels, or plain output.
- Reviewing whether a displayed trade has enough actionable detail.

## Documentation Boundary

Only document behavior confirmed in code, tests, or current CLI help.
If behavior is uncertain, mark it as `verify in code`.
Do not describe planned or desired behavior as current behavior.

## Confirmed Scan Output

- `scan` prints a `Checklist Scan` panel with symbol, expiration, and DTE.
- It prints a `Portfolio Health` panel before candidate panels.
- Candidate panels include:
  - status and strategy
  - credit
  - max risk
  - credit/width
  - credit/risk
  - fill quality
  - bid/ask spread quality
  - short delta
  - DTE
  - short legs
  - warnings, liquidity tags, and block reasons when present
  - verdict with minimum/preferred credit and entry guidance

## Confirmed Watchlist Output

- `scan-watchlist` prints:
  - watchlist/manual symbol title
  - summary counts for PASS, SKINNY, PORT-BLOCK, SETUP-BLOCK, and NO-TRADE
  - portfolio risk summary
  - results table with symbol, status, strategy, fill, credit/width, risk, and note
  - best actionable setup / best setup if portfolio risk allowed
  - scan context metadata in the Next panel: watchlist title, total symbols scanned, timestamp, skipped IVR count, skipped thesis count, skipped liquidity count, and best setup status
  - best setup actionability reason, including clean actionable setup requirements or the non-actionable blocker summary
  - main no-trade reason and skipped-liquidity count
  - data-quality panel when `MarketDataStatus` is passed
- Watchlist expanded setup details include candidate data confidence, quote source/freshness, and Greek source/freshness.
- Watchlist data-quality output can summarize fresh quote/Greek counts plus stale, fallback, and missing counts.

## Confirmed Monitor and Journal Output

- `monitor` reports portfolio state, position rows, P/L, risk, threat, action, and next action.
- `monitor --include-legs` includes leg detail.
- `monitor --debug-live-pnl` prints live P/L debug details.
- `journal` lists recent trades and live P/L for open trades when available.
- `stats` prints overall stats and group stats by strategy, symbol, and DTE.
- `sync-journal` prints index 0DTE history backfill imported/skipped counts when the recent account-history backfill is enabled.
- `sync-journal` prints the persistent 0DTE dashboard update status when a dashboard output path is configured.
- `sync-journal` prints non-index history imported/skipped counts when `--other-history-backfill-days` is enabled and reports the all-other-trades dashboard update status when configured.
- `dashboard` prints the normal journal-sync result before starting the local dashboard server; it does not silently skip the tastytrade refresh.
- `dashboard --no-initial-sync` deliberately skips only the startup sync. Its served page exposes a `Sync journal` button with background progress and a concise final result; overlapping sync requests are refused.
- `other-dashboard --no-initial-sync` likewise skips only its startup sync. Its served page exposes the same token-protected background sync lifecycle and reloads the current month, view, symbol, and strategy query state after success or a recoverable warning; fatal errors leave the current page intact.
- `spx-0dte-add` confirms the generated/used trade ID, SPX strategy, strikes, opened date, and realised P/L or `UNKNOWN`.
- `history-journal-repair-preview` uses a compact default table; selecting one `--suggestion-id` shows full evidence, legs, reason, next step, and current apply eligibility.
- `history-journal-apply` labels dry-run, confirmed, and refused outcomes explicitly. Dry runs confirm that no journal rows or trade events changed; confirmed applies report one journal row changed and zero trade events changed.
- `spx-0dte-dashboard` writes a browser-viewable month calendar where each day shows compact per-trade P/L values with index labels, the day net realised P/L, and a final weekly total box for each week row.
- The generated browser page and title are branded `Anti-Vestor Premium Popper Trades`.
- The default index dashboard includes only clean two-leg `put-credit-spread` and `call-credit-spread` journal rows for `SPX`/`SPXW` and `RUT`/`RUTW`; complex structures such as iron flies are excluded.
- The index dashboard has `All qualifying`, `SPX`, and `RUT` browser filters. Selecting one recalculates the visible daily, weekly, and monthly P/L and trade counts, and the selection persists across the dashboard's automatic refresh.
- The index dashboard compares the selected month with all tracked qualifying trades for win rate, average P/L, average winner/loser, profit factor, return on max risk, maximum drawdown, and maximum losing streak. These metrics use dashboard realised P/L, exclude unknown-P/L rows from calculations, show known/total coverage, and recalculate with the index filter.
- Its separate `All-time analysis` view keeps the monthly calendar unchanged and expands the full tracked dataset with expectancy, payoff and recovery ratios, median/best/worst trades, streaks, average trade return on risk with coverage, trading-day consistency, cumulative and monthly P/L charts, monthly history, and index/strategy/weekday breakdowns. The global index filter recalculates the complete view.
- The dashboard's `Trade details` tab shows matched entry and exit legs, broker order numbers, strategy-level entry credit and exit cost, gross transaction P/L, commissions/fees, net transaction P/L, dashboard-basis P/L, dashboard P/L, and a MATCH/CHECK status.
- Clicking a matched calendar trade or `View card` opens a focused trade card with the index, date, credit collected, cost to close, trade result, and attached screenshot. Screenshot attachment is available when the dashboard runs with `--serve`.
- A served trade card refreshes its saved screenshot state each time it opens, rather than relying on the HTML state present when the server started.
- Served dashboard pages do not auto-refresh away from the active trade card; only standalone file views retain the generated 30-second refresh directive.
- After a browser-triggered sync succeeds or completes with a recoverable warning, the served page reloads its current URL. A fatal sync error leaves the existing page and generated dashboard intact.
- The calendar view displays the full selected month and includes previous, next, and current-month navigation when served locally.
- `sync-journal` reports the number of dashboard transaction details refreshed from the API, or an explicit API-refresh failure while preserving the existing cache.
- Trade-detail rows show exact entry and exit timestamps with UTC offset and are ordered by entry timestamp, earliest first within each trading day.
- Normal closing orders tally to the dashboard on gross fill cashflows. Cash-settled exits tally on gross opening credit plus broker settlement totals because the journal includes cash-settlement fees in the closing cashflow.
- Generated dashboard HTML refreshes every 30 seconds so the persistent file can stay open in a browser while later syncs rewrite it.
- Dashboard totals do not include trades with unknown realised P/L; those trades stay visible as unresolved entries.
- The all-other-trades dashboard uses the Premium Popper visual style but remains a separate view. It excludes SPX/SPXW, XSP/XSPW, and RUT/RUTW and shows all-time net P/L, closed trades, win rate, expectancy, average P/L, average premium capture, average debit return, and open/adjusted counts.
- Its calendar includes non-0DTE trades by opening date. Its history table shows opened/closed dates, symbol, strategy, expiration, DTE, strikes, quantity, opening price, max risk, realised P/L, return, premium capture, P/L source, and status, with symbol and strategy filters.
- `toc other-dashboard` serves the generated page on localhost and its previous/next month links request a freshly rendered calendar month. Static `--no-serve` output does not provide interactive month regeneration.
- The all-other-trades `12-month view` shows January through December for the selected year with one realised net P/L figure per month, coloured by profit/loss/flat. Previous/next year links preserve the annual view, and selecting a month opens its detailed calendar.
- The all-other-trades 30-second refresh reloads the browser's current URL, so Calendar, 12-month, and Trade History tab selections persist across refreshes.
- Trade History writes its symbol and strategy selections into the current URL and restores them on load, so both filters persist across the 30-second refresh.
- The all-other-trades summary reports `Exact Duplicates Excluded`. Duplicate display rows require an exact account/structure/close-time/realised-P/L signature; the richer history-backed row is retained for calendar and history totals.
- All-other-trades history uses semantic result labels: active lifecycle rows show `OPEN` with `N/A` return/capture and `Not realised`; closed rows without a matched close show `UNRECONCILED`; debit capture is `N/A`; undefined-risk short structures show `UNDEFINED` risk and `N/A` return. `UNKNOWN` is reserved for missing evidence that should be available.

## Do Not

- Do not emit recommended trades without strikes, expiration, credit, and risk.
- Do not claim single-symbol `scan` prints the watchlist data-quality panel; `verify in code`.
- Do not hide degraded or missing market data in output changes.
