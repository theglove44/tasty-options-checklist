# Journal Rules

## Read this when

- Changing SQLite journal schema, sync-journal, journal display, stats, or trade records.
- Working with `trades.sqlite3` or local trading data.
- Changing live P/L display for journaled open trades.

## Documentation Boundary

Only document behavior confirmed in code, tests, or current CLI help.
If behavior is uncertain, mark it as `verify in code`.
Do not describe planned or desired behavior as current behavior.

## Confirmed Storage

- Default database path is `trades.sqlite3`.
- Schema and migrations are defined in `journal/db.py`.
- Trade rows map to `JournalTrade` in `journal/models.py`.
- Raw historical account-history rows are stored in `raw_account_transactions`.
- Stage 3 normalized historical candidate rows are stored in `normalized_history_fills`, linked one-to-one by `raw_id`.
- Journal rows support credit and debit openings with nullable `entry_credit`, `entry_debit`, `opening_side`, `max_risk`, `max_profit`, and `premium_capture`.
- `init_db()` creates the `trades` table and missing known columns.
- Indexes are created for:
  - `trade_id`
  - `status`
  - `symbol`
  - `strategy_type`
  - raw transaction account/hash/status lookups
  - normalized history fill raw id, account/time, account/order, underlying/expiration, and status lookups

## Confirmed Commands

- Current CLI commands include:
  - `.venv/bin/python tasty_checklist.py sync-journal`
  - `.venv/bin/python tasty_checklist.py journal`
  - `.venv/bin/python tasty_checklist.py stats`
  - `.venv/bin/python tasty_checklist.py history-import`
  - `.venv/bin/python tasty_checklist.py history-raw`
  - `.venv/bin/python tasty_checklist.py history-normalize`
  - `.venv/bin/python tasty_checklist.py history-fills`
  - `.venv/bin/python tasty_checklist.py history-lifecycles-preview`
  - `.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview`
  - `.venv/bin/python tasty_checklist.py history-journal-audit`
  - `.venv/bin/python tasty_checklist.py history-journal-repair-preview`
  - `.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id ID`
  - `.venv/bin/python tasty_checklist.py spx-0dte-add`
  - `.venv/bin/python tasty_checklist.py spx-0dte-dashboard`
  - `toc dashboard`
  - `toc other-dashboard`
  - `.venv/bin/python tasty_checklist.py other-trades-dashboard`
- `journal` filters confirmed by help/code:
  - `--open`
  - `--closed`
  - `--symbol`
  - `--strategy`
  - `--days`
  - `--limit`
  - `--only-winners`
  - `--only-losers`
  - `--account`
  - `--quote-timeout`
  - `--debug-live-pnl`

## Confirmed Behavior

- `sync-journal` upserts currently open grouped strategies, including credit spreads, iron condors, single-leg long/short options, and unknown/complex option groups.
- `sync-journal` keeps the stored `opened_at` and `dte_at_entry` of an already-tracked open trade. New open trades are stamped with the sync date (first seen), not the broker fill time.
- `realised_pnl` is gross of commissions and fees for every exit. Index cash settlements use the broker `value`, not `net-value`, because `net-value` includes the settlement fee. The dashboard transaction view compares on the same gross basis.
- On the other-trades dashboard, Recently Closed and the trade drawer use `realised_pnl_source` to distinguish fills, CSV reconciliation, expiry and cash settlement. Fee verification separately requires complete order-level evidence in `normalized_history_fills`. A recorded close can have unverified fees and no after-cost P/L.
- `sync-journal` stores new broker transactions in `raw_account_transactions` and `normalized_history_fills` for the longer of its two backfill windows, so fees can be verified without running `history-import` and `history-normalize`. A failed refresh gives a sync warning and leaves the journal rows as they were.
- Fee matching uses the order references recorded by history backfill. A live-synced trade has none, so its fills are found from the contracts: the fills must take them from flat to flat at the recorded close, match the quantity, gross P/L, cashflows and times exactly, and belong to no other trade. A backfilled trade without its references stays unverified. For a roll, each trade is charged only for its own fills in the shared order.
- A `CSV_RECONCILED` trade is matched from its contracts in the same way, and the fills must open with the orders in its notes. A `[MULTI-ORDER-LIFECYCLE]` trade uses every order in its notes and is checked on contracts, total gross P/L and times, because it stores only its first order's opening cashflow.
- Expiration, exercise, assignment and cash-settlement rows can complete a close. Each exercise or assignment needs its matching cash row, and each row's net value must equal its gross value less its listed fees.
- When the broker revises a stored transaction, fee matching uses the latest stored version.
- `sync-journal` skips an expired underlying and expiration while the broker has removed only some of its legs. Existing rows stay unchanged, no new row is created, and the output names what was skipped. Settling means an exercise, assignment, or expiration row dated on or after expiry exists while legs are still open, or a journalled leg is gone without a closing fill. If account history is unavailable, every expired position still held is skipped. A later sync closes the trade once all its legs are gone.
- `sync-journal` keeps overlapping same-underlying/same-expiration adjusted structures in one lifecycle when retained legs connect the old and current structure.
- Adjusted journal rows use status `ADJUSTED` and store `ROLL` or `ADJUSTMENT` rows in `trade_events`.
- `sync-journal` repairs already-split lifecycles by linking `CLOSED` unknown rows to related same-symbol/same-expiration open rows with a `POSSIBLE_ADJUSTMENT` event and no invented P/L.
- If an adjusted lifecycle has closed-leg fills, only the disappeared legs contribute realised adjustment P/L. If fills cannot be reconciled, the trade stays open as adjusted and carries `[ADJUSTMENT-PNL-UNKNOWN]`.
- `sync-journal` marks missing open trades closed for the selected source account only when no related adjusted structure is retained.
- `sync-journal` backfills recent closed SPX/SPXW and RUT/RUTW 0DTE defined-risk spreads from account history so intraday trades opened and closed between sync runs can still become journal rows.
- Index 0DTE history backfill reconstructs supported spread structures from matched opening fills plus either closing fills, broker cash-settlement rows, or zero-value expiration removals. It skips rows it cannot classify or match without inventing P/L.
- `sync-journal` updates the persistent `index-0dte-dashboard.html` browser dashboard by default after syncing; use `--dashboard-output` to choose another path or `--no-dashboard` to skip the write.
- Sync output warns that closed order import is best-effort and unknown exits stay `NULL`.
- Open journal rows can show live P/L when matching live strategy and quotes are available.
- The alert stream records the broker IV rank for each position opened that New York day in `entry_ivr_observations`, normally within one refresh interval of the open. It keeps the first reading per account, symbol, and broker open time, and retries failed reads on the next refresh. `SPXW`/`RUTW` positions use the `SPX`/`RUT` rank.
- Journal sync fills a missing `ivr_entry` from a stored reading for the same account and symbol whose open time is within five minutes of the trade's. This covers trades opened and closed between syncs. Without a stored reading, sync uses the current rank only for positions opened that New York day; otherwise `ivr_entry` stays `NULL`.
- Journal sync records available underlying spot when it first tracks an open trade. Exit spot is recorded only when a closing fill is reconciled and a spot quote is available within five minutes after execution. Existing context values are preserved.
- Monitor and the alert stream save the latest valid mark per open journal trade per New York date. The stream attempts a capture once a minute using quotes received in the last 90 seconds. The stored capture timestamp shows how close the observation was to the session end.
- Marks use bid prices for longs and ask prices for shorts. Mark value is the signed dollar cashflow from closing the current legs, and unrealised P/L uses their broker-reported cost basis. Prior realised adjustments are separate. Spot and IV rank are nullable. The trade detail API exposes the marks and their minimum and maximum sampled unrealised P/L. Older journals without the marks table return an empty history.
- Journal summaries include adjusted lifecycle count. Linked split-repair parent rows show current linked structure, current risk, live P/L when available, and unknown lifecycle P/L instead of plain closed-unknown text.
- Single-leg long calls/puts are debit trades. Their max risk is debit paid times contract multiplier and live return is calculated against debit paid.
- Short single options and unknown complex groups are stored for review when risk cannot be safely defined.
- Stats include win rate, realised P/L, expectancy, premium capture for credit trades, return on debit for debit trades, hold days, and group tables.
- Stats count active `ADJUSTED` and `REVIEW` rows as open lifecycle trades but exclude linked split-repair marker rows from active open counts; unknown adjustment P/L is not included in realised expectancy.
- `spx-0dte-add` manually creates SPX-only zero-DTE journal rows for dashboard use; it sets expiration to the trade date, `dte_at_entry = 0`, and marks realised P/L as `MANUAL` when `--pnl` is provided.
- `spx-0dte-dashboard` writes a standalone HTML month calendar from journal rows for a selected symbol set, defaulting to `INDEX`.
- `toc dashboard` (or `toc d`) is the one-command launcher: it runs the normal `sync-journal` workflow first, including API transaction-detail refresh and dashboard regeneration, then opens the screenshot-enabled localhost dashboard.
- The served index dashboard has a token-protected `Sync journal` action. It runs one background sync at a time, displays running/success/warning/error state, reloads after successful regeneration, and preserves the previous dashboard after failure.
- `dashboard --no-initial-sync --no-open` and `other-dashboard --no-initial-sync --no-open` start served dashboards quietly from local journal data. `scripts/install_dashboard_service.sh` installs both as macOS user LaunchAgents with automatic restart; the all-other-trades service uses port 8766 by default.
- Served dashboard sync actions share a non-blocking lock under an external private data root, so the index and all-other-trades services cannot sync the same journal concurrently. Repo-local legacy data intentionally does not create a runtime lock.
- The persistent service installer defaults to `0.0.0.0` for LAN and Tailnet access. `--host tailscale` limits it to the active Tailnet interface and `--host 127.0.0.1` limits it to the Mac. Regardless of bind address, the dashboard server drops any client that is not loopback, private-LAN, or Tailscale (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`).
- `toc other-dashboard` (or `toc other`) syncs the journal, backfills one year of safely matched closed non-index option history by default, regenerates `other-trades-dashboard.html`, and serves it on localhost port 8766 so previous/next month links regenerate the selected calendar. `--no-serve` writes a static file without interactive month navigation.
- The all-other-trades dashboard shows every journal row the SPX/RUT 0DTE dashboard does not, so each trade appears on exactly one dashboard. It excludes only same-day two-leg SPX/SPXW/RUT/RUTW credit spreads, and so includes all XSP trades and any index iron condors, iron flies, debit spreads, unknown-complex rows and multi-day index trades. It includes open, adjusted, review, closed, and expired rows. History backfill into this dashboard imports every opening order except same-day SPX/SPXW/RUT/RUTW orders (which the index 0DTE importer handles), so XSP trades and multi-day SPX/RUT trades, including cash-settled ones, are imported by the all-other-trades Sync with the 365-day look-back.
- The all-other-trades dashboard has monthly calendar, close-month overview, Performance, and trade-history views. Calendar placement stays on opening date; realised performance uses close date. Performance reports known-P/L coverage, grouping, drawdown, and open exposure separately.
- Verified live broker NLV snapshots are additive local rows keyed by account and date. The freshest capture is retained for that key. Account-NLV plus non-index journal-P/L scenarios require one selected or unambiguous account, a verified snapshot, and at least three completed calendar months; they are explicitly non-forecast additive scenarios and exclude deposits/withdrawals from the P/L trend.
- Non-index history backfill imports only supported option structures with one unambiguous opening strategy and a complete matching close or expiration. It stores DTE, opening cashflow, risk when defined, realised P/L, return basis, premium capture for credits, and the P/L source; unmatched and unknown-complex structures are skipped. A three-strike, single-expiration call or put butterfly opened in one order (+1/−2/+1, split fills merged) is imported as `long-call-butterfly`/`long-put-butterfly` when the wings are equal, or `call-broken-wing-butterfly`/`put-broken-wing-butterfly` when they are not. Its max risk and max profit are the worst and best expiry payoff after the opening debit or credit. A butterfly built over two opening orders on the same symbol, expiration and option type (for example a credit spread later turned into a fly) is joined into one trade opened at the first order, provided none of the first order's contracts were closed in between; it then closes through split close orders or expiration/settlement like any other trade. A call or put debit vertical opened in one order is imported as `call-debit-spread`/`put-debit-spread` with max risk equal to the debit and max profit equal to width minus debit. History duplicate matching treats a live-synced `unknown-complex` row with the same expiration, strikes, quantity and close as the same trade. The SPX/RUT 0DTE history importer also imports same-day call and put debit spreads (risk = debit). It first identifies every order that turns a credit spread into a butterfly and keeps that order inside the spread's `[BUTTERFLY-ADJUSTED]` lifecycle, so an adjustment that is itself a debit spread is never imported twice. Index debit spreads are shown on the all-other-trades dashboard. CSV money columns (`Value`, `Total`) are parsed with thousands separators removed, so cash settlements of $1,000 or more import from CSV exports. History imports label an iron condor whose short put and short call share a strike as `iron-fly` (risk = width minus credit, as for condors); duplicate matching and lifecycle family rules treat `iron-fly` and `iron-condor` as the same structure, because live sync still labels open iron flies `iron-condor`. Live position grouping still recognises only symmetric butterflies and records open debit spreads as `unknown-complex`.
- Non-index history backfill follows contract-matched roll orders through the final close and records the complete chain as one realised lifecycle. It also keeps a two-expiration call or put calendar opened and closed as one lifecycle. The all-other-trades dashboard replaces earlier standalone rows only when at least two contract/time-matched components have known P/L that sums exactly to the reconstructed lifecycle; otherwise it keeps the earlier rows and excludes the unverified reconstruction. A lifecycle with no earlier standalone rows at all is shown as-is, because nothing can be double counted.
- Non-index history duplicate matching accepts either the same opening date or an exact close signature: account, symbol, strategy, expiration, quantity, strikes, close timestamp, and realised P/L. When the matching existing row has unknown realised P/L (for example a live-synced row closed after its position disappeared without a closing fill), the verified history close overwrites that row in place, keeping its trade id and merging notes/tags with `[HISTORY-BACKFILL]`, instead of leaving the trade unreconciled. The dashboard collapses existing exact-close duplicates, prefers the richer `[HISTORY-BACKFILL]` row, and reports how many rows were excluded; trades with different close times remain separate.
- A sync repairs safe derived journal metadata only: realised credit rows receive effective premium capture when verified opening cashflow or credit exists, and strictly matched long call/put butterflies receive finite debit-risk metadata. It does not alter source fills, account, legs, identity, or import history.
- The dashboard's default `INDEX` view includes `SPX`/`SPXW` and `RUT`/`RUTW`; use `--symbol SPX` or `--symbol RUT` for one index.
- The generated dashboard HTML includes a 30-second browser refresh so an open persistent file reloads after later syncs update it.
- Dashboard inclusion requires an SPX/SPXW or RUT/RUTW zero-DTE journal row classified as a `put-credit-spread` or `call-credit-spread` with exactly two recorded legs. Iron flies, iron condors, other strategies, and rows without a clean two-leg structure are excluded.
- Dashboard viewers can filter qualifying rows to all indexes, SPX only, or RUT only; daily, weekly, and monthly trade counts and realised-P/L totals are recalculated from the visible rows.
- The index dashboard keeps its monthly calendar metrics and adds a separate all-time analysis view for deeper trade, drawdown, streak, day, month, index, strategy, and weekday performance. Unknown-P/L rows remain in coverage counts but are excluded from calculated results.
- Matched calendar trades and Trade details rows open a trade card showing index, date, entry credit, close cost, dashboard result, and an optional screenshot.
- `spx-0dte-dashboard --serve --open` binds a screenshot-enabled dashboard to `127.0.0.1`; uploads are validated images up to 15 MB and stored in the ignored `index-0dte-trade-images/` directory by stable trade-card ID.
- The served calendar visibly labels its selected month and previous, next, and current-month links regenerate that month in place. Server startup claims the port before opening a browser and reports an occupied port without a traceback.
- Dashboard regeneration discovers existing stable-ID screenshots and keeps them linked. Use `--screenshot-dir` for a standalone dashboard or `sync-journal --dashboard-screenshot-dir` to choose another local image directory.
- While served locally, opening a trade card queries the screenshot store by stable card ID so newly uploaded images remain visible after leaving and reopening the card even when the original HTML predates the upload.
- The localhost server strips the standalone HTML 30-second refresh directive before responding, so an open trade card or other interactive view is not reset to the calendar. The refresh directive remains in files opened directly without `--serve`.
- `sync-journal` refreshes the ignored local transaction-detail cache directly from the tastytrade account-history API before regenerating the dashboard. It starts at `--dashboard-transactions-start`, otherwise the cached start date, otherwise the current year start. Use `--no-dashboard-transactions-api` to reuse the existing cache without an API refresh.
- `spx-0dte-dashboard --transactions-csv PATH --transactions-start YYYY-MM-DD` remains available as a manual cache seed or fallback, but normal dashboard updates do not require a downloaded CSV.
- Dashboard transaction matching uses trade date, normalized index, strategy, and strikes. A qualifying credit spread adjusted into a symmetric butterfly and then expired is reconciled as one lifecycle: the detail shows the adjustment, expiry settles all butterfly legs, and the realised P/L includes both opening orders. Other unmatched four-leg orders remain excluded.
- Dashboard day cells show compact per-trade P/L values with the normalized index label only, while daily, weekly, and monthly totals sum only known `realised_pnl` values; trades with unknown P/L remain visible as unresolved rows.
- `history-import` stores raw tastytrade account-history payloads without writing to `trades` or `trade_events`.
- `history-normalize` reads RAW account-history rows and writes one audit candidate row per raw row to `normalized_history_fills`, marking futures options as `UNSUPPORTED_INSTRUMENT` and money movements as `NON_TRADE`.
- `history-fills` displays normalized historical candidate rows without reconstructing lifecycles or mutating journal rows.
- `history-lifecycles-preview` groups `NORMALIZED` history fills into preview-only order structures without matching opens to closes, calculating lifecycle P/L, or writing journal rows.
- `history-lifecycle-matches-preview` matches Stage 4 preview groups in audit mode only, showing matched, unmatched, ambiguous, possible-adjustment, and ignored low-confidence rows without calculating official realised P/L or writing journal rows. It supports filters for underlying, strategy, status, confidence, order id, and limit.
- `history-journal-audit` compares Stage 5 historical lifecycle match preview rows against existing journal trades in read-only mode, reporting matched, missing, journal-only, mismatch, possible-adjustment review, and low-confidence findings without writing `trades` or `trade_events`.
- `history-journal-repair-preview` converts Stage 6 audit findings into read-only `CREATE_CANDIDATE`, `REVIEW_EXISTING`, `REVIEW_ADJUSTMENT`, `IGNORE_LOW_CONFIDENCE`, and `NO_ACTION` suggestions without applying repairs or writing `trades` or `trade_events`.
- `history-journal-apply` dry-runs one selected suggestion by default and only inserts one journal row when `--confirm` is supplied and the suggestion is a complete high-confidence `CREATE_CANDIDATE`. It refuses unsafe or duplicate suggestions, leaves official realised P/L unknown, and does not write `trade_events`.

## Do Not

- Do not treat `trades.sqlite3` as source logic.
- Do not commit personal trading data or account numbers.
- Do not document generic manual `journal add` or `journal close` as current CLI behavior; `spx-0dte-add` and `journal-set-exit` are the confirmed manual commands.
- Do not infer IVR, exits, or realised P/L when source data is missing.

### Reconciled broker exports

- The account-scoped option CSV import stores verified transaction groups in `csv_trade_evidence`. The linked `csv_order_owners` table prevents a later backfill from importing individual orders from those groups again. A journal edit to the account, legs, timestamps or gross result invalidates the association.
- Expiration removals can carry closing actions. Use the Receive Deliver subtype and exact contract quantities. A cash assignment or exercise has a removal and a separate cash row. Count the quantity once and include both cash flows.
- Trade Lab uses the sum of the broker's rounded USD Total column for after-cost results. The CSV combines non-commission fees. Show these with rounding included and never infer separate clearing, regulatory or exchange fees. Unallocated account adjustments stay outside individual trades.
- Adjusted 0DTE butterflies retain the initial spread on the index dashboard. CSV evidence records the entire adjusted position. The standard option CSV importer excludes futures. Separately audited futures groups can appear in the journal with CSV evidence.
