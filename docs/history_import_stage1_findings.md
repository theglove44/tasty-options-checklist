# Historical Import Stage 1 Findings

Scope: inspection only. This note identifies safe integration points for a future additive historical tastytrade transaction import. It does not describe implemented historical reconstruction behavior.

## Current Relevant Files

- `tasty_checklist.py` - main CLI and most business logic. It owns auth/session helpers, live account/position lookup, open-position strategy grouping, journal sync, closed-fill repair, adjustment lifecycle handling, command definitions, and output formatting.
- `journal/db.py` - SQLite schema, migrations, table rebuilds, indexes, and persistence helpers for journal rows and trade events.
- `journal/models.py` - dataclasses and column lists for `JournalTrade` and `TradeEvent`.
- `journal/stats.py` - journal statistics, premium capture, return on debit, expectancy, grouping, and best/worst setup summaries.
- `tasty/watchlists.py` - separate tastytrade session helper and watchlist API access.
- `tests/test_risk.py` - deterministic tests covering risk, scanner behavior, journal sync, fill reconciliation, adjustment lifecycle, split repair, single-leg debit support, and stats.
- `docs/agent/journal-rules.md` - confirmed journal behavior and invariants.
- `docs/agent/live-data.md` - confirmed tastytrade/DXLink/account data access behavior.
- `trades.sqlite3` - local user data. Do not treat as source logic.

## Existing Journal Schema Summary

The current journal database is managed in `journal/db.py`.

Current tables:

- `trades` - one row per journal lifecycle/current trade record. Key columns include `trade_id`, open/close timestamps, symbol, strategy type, expiration, quantity, strikes, entry/exit credit/debit, net opening/closing cashflow, risk/profit fields, realised P/L fields, status, source account, and `legs_json`.
- `trade_events` - lifecycle event rows for adjustments, rolls, possible adjustments, manual notes, and P/L repair context. Key columns include `event_id`, `trade_id`, `timestamp`, `event_type`, `legs_closed`, `legs_opened`, `realised_pnl`, `net_cashflow`, `linked_trade_id`, and notes.

Schema and migrations are simple and centralized:

- `SCHEMA`, `EVENT_SCHEMA`, `MIGRATIONS`, and `EVENT_MIGRATIONS` live in `journal/db.py`.
- `init_db()` creates both tables, adds missing known columns, handles one legacy rebuild path for nullable trade columns, and creates indexes for trade IDs, status, symbol, strategy, event trade IDs, and event type.
- `JournalTrade`, `TradeEvent`, `TRADE_COLUMNS`, and `TRADE_EVENT_COLUMNS` live in `journal/models.py`.

Do not add raw historical API payloads to `trades` or `trade_events`. Those tables already represent interpreted journal state.

## Existing API Access Pattern

The main CLI uses this pattern:

- `Settings.from_env()` loads `.env` values including `TASTYTRADE_CLIENT_SECRET`, `TASTYTRADE_REFRESH_TOKEN`, `TASTYTRADE_IS_TEST`, and optional `TASTY_ACCOUNT_NUMBER`.
- `make_session(settings)` creates a `tastytrade.Session`.
- `unwrap_sdk(value)` resolves sync or awaitable SDK return values.
- `get_account(session, settings, account_number)` resolves the selected tastytrade account.
- Account methods are called from async command flows, usually inside defensive `try` blocks that produce degraded output rather than invented data.

Confirmed current account/API reads:

- Positions and balances: `live_open_strategy_context()` and `live_portfolio_state()` call `account.get_positions(session)` and `account.get_balances(session)`.
- Option chains: scanner flows call `tastytrade.instruments.get_option_chain`.
- Watchlists: `tasty/watchlists.py` calls tastytrade private/public watchlist APIs.
- Recent order fills: `fetch_recent_closing_fills()` calls `account.get_order_history(... statuses=[OrderStatus.FILLED] ...)` and parses leg fills.
- Recent account history: `fetch_recent_closing_fills()` also calls `account.get_history(...)` and parses close transactions as a fallback/source of closing fills.

No full historical importer exists. I found no command dedicated to raw transaction import, no raw account activity table, and no order-chain reconstruction logic. Current `account.get_history(...)` use is scoped to recent close-fill repair for existing journal rows.

## Existing Journal Commands

Command definitions and dispatch live in `tasty_checklist.py`.

- `sync-journal` is defined in `build_parser()` and handled by `sync_journal(args)`.
- `journal` is defined in `build_parser()` and handled by `show_journal(args)`.
- `stats` is defined in `build_parser()` and handled by `show_stats(args)`.
- Manual repair helpers are also exposed: `journal-set-exit`, `journal-add-adjustment`, and `journal-set-adjustment-pnl`.

These command outputs should remain unchanged during the import staging work.

## Existing Fill, Position, Repair, and Lifecycle Logic

Current positions flow:

- `position_to_leg()` converts tastytrade option positions into `PositionLeg`.
- `group_open_strategies()` groups live option legs by underlying/expiration into open strategy shapes, including credit spreads, iron condors, single-leg long/short options, short strangles, and unknown complex groups.
- `journal_trade_from_strategy()` converts a grouped open strategy into a `JournalTrade`.

Current fill and close reconciliation flow:

- `ClosingFill` is the current normalized fill shape used only for close reconciliation.
- `closing_fill_from_order_leg()` parses closing fills from order history legs.
- `closing_fill_from_transaction()` parses closing fills from account history transactions.
- `fetch_recent_closing_fills()` fetches recent filled order history and account history for a date range.
- `reconcile_trade_close_from_fills()` matches closing fills to stored journal legs and calculates realised P/L from opening cashflow plus closing cashflow.
- `trade_with_reconciled_close()` writes reconciled or unknown close state back into a `JournalTrade`.

Current adjustment/roll lifecycle flow:

- `parse_journal_legs()`, `matching_legs()`, `disappeared_legs()`, and `replacement_legs()` compare stored and current legs.
- `adjustment_classification()` classifies retained/replaced-leg changes as roll, partial adjustment, full close, or unknown complex.
- `find_lifecycle_match()` keeps compatible adjusted structures in one lifecycle when retained legs connect old and current structures.
- `reconcile_adjustment_from_fills()` reconciles disappeared legs only; if fills are unavailable, adjustment P/L remains unknown.
- `create_adjustment_event()` records `ROLL` or `ADJUSTMENT` rows in `trade_events`.
- `repair_split_lifecycle_candidates()` links already split closed-unknown rows to related open structures with `POSSIBLE_ADJUSTMENT` events without inventing P/L.
- `repair_closed_unknown_journal_trades()` retries closed-unknown repair using recent closing fills.

This logic is useful later, but the first historical import stage should not feed it directly. Raw import should land in a separate auditable table first.

## Where to Add Raw Historical Storage

Add the first raw import table in `journal/db.py`, next to the existing schema constants and inside `init_db()`.

Recommended table name: `raw_account_transactions`.

Minimum suggested columns:

- `raw_id INTEGER PRIMARY KEY AUTOINCREMENT`
- `source_account TEXT NOT NULL`
- `source_type TEXT NOT NULL` - initially `account_history`; later possibly `order_history`
- `external_id TEXT` - tastytrade transaction/order/fill ID if exposed by SDK
- `transaction_time TEXT` - raw transaction timestamp if present
- `import_start_date TEXT NOT NULL`
- `import_end_date TEXT NOT NULL`
- `page_offset TEXT`
- `fetched_at TEXT NOT NULL`
- `raw_json TEXT NOT NULL`
- `raw_hash TEXT NOT NULL`
- `normalization_status TEXT NOT NULL DEFAULT 'RAW'`
- `notes TEXT DEFAULT ''`

Recommended indexes/constraints:

- unique index on `(source_account, source_type, raw_hash)` for idempotent raw capture.
- index on `(source_account, transaction_time)`.
- index on `normalization_status`.

Keep this table independent from `trades.trade_id` and `trade_events.event_id`. Linkage should only be added after normalization/reconstruction proves reliable.

## Minimum New Files and Functions

Smallest safe addition for Stage 2:

- `journal/db.py`
  - Add raw table schema/migrations/indexes.
  - Add `upsert_raw_account_transaction(...)`.
  - Add `list_raw_account_transactions(...)` for audit/debug output.
- `journal/models.py`
  - Add a small `RawAccountTransaction` dataclass and column list only if it reduces duplication. Otherwise, keep Stage 2 storage helper dict-based.
- `tasty/history.py`
  - Add API fetch helpers that reuse the existing session/account pattern and return raw SDK objects serialized to plain JSON-compatible data.
  - Start with `account.get_history(...)` only.
- `tasty_checklist.py`
  - Add one command wrapper that resolves settings/session/account, calls the history fetcher, stores raw rows, and prints counts only.
- `tests/test_history_import.py` or focused additions to `tests/test_risk.py`
  - Cover schema creation, idempotent raw upsert, JSON preservation, account scoping, and CLI argument parsing.

Avoid adding lifecycle reconstruction, P/L calculation, or journal-row creation in the same stage as raw import.

## Suggested Command Names

Recommended:

- `history-import` - fetch and store raw account history transactions.
- `history-raw` - inspect stored raw imported rows without normalization.

Possible flags:

- `--account`
- `--start-date YYYY-MM-DD`
- `--end-date YYYY-MM-DD`
- `--dry-run`
- `--limit`
- `--debug`

Do not reuse `sync-journal` for historical import. `sync-journal` currently means "sync current open grouped strategies and best-effort recent close repair"; historical raw import should be explicitly separate.

## Risks and Unknowns

- Tastytrade SDK `account.get_history(...)` pagination behavior needs verification for long date ranges.
- Raw transaction objects may not expose stable IDs; hashing raw normalized JSON may be required for idempotency.
- SDK object serialization needs a careful, deterministic helper; do not rely on string reprs.
- Transaction action values may differ from the close-only assumptions in `closing_fill_from_transaction()`.
- Multi-leg orders, partial fills, assignments, exercises, expirations, fees, commissions, futures, equities, cash movements, transfers, and corporate actions may appear in account history.
- Timezone handling must be explicit before ordering events into lifecycles.
- Existing strategy grouping is based on current open positions, not historical order chains.
- Existing close repair only reconciles disappeared/stored legs and should not be treated as a general historical lifecycle builder.
- `trades.sqlite3` may contain personal/account data; tests must use temporary databases.
- Historical import must not invent P/L when opening/closing cashflows or fees are missing.

## Recommended Stage 2 Scope

Stage 2 should be raw import only:

1. Add `raw_account_transactions` schema, indexes, and deterministic tests.
2. Add a minimal tastytrade account-history fetch helper around `account.get_history(...)`.
3. Serialize each raw transaction to JSON and store it before any normalization.
4. Add `history-import --start-date --end-date [--account] [--dry-run]` that prints fetched/stored/skipped counts.
5. Add `history-raw --limit [--account]` or a debug-only equivalent to inspect stored raw rows.
6. Do not create or update `trades` or `trade_events`.
7. Do not calculate lifecycle P/L.
8. Do not parse order chains or reconstruct rolls yet.

Stage 3 can then normalize raw rows into fills. Stage 4 can attempt lifecycle reconstruction and compare output against existing journal behavior without mutating journal rows by default.
