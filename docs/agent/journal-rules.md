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
- `init_db()` creates the `trades` table and missing known columns.
- Indexes are created for:
  - `trade_id`
  - `status`
  - `symbol`
  - `strategy_type`

## Confirmed Commands

- Current CLI commands include:
  - `.venv/bin/python tasty_checklist.py sync-journal`
  - `.venv/bin/python tasty_checklist.py journal`
  - `.venv/bin/python tasty_checklist.py stats`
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

- `sync-journal` upserts currently open grouped strategies.
- `sync-journal` marks missing open trades closed for the selected source account.
- Sync output warns that closed order import is best-effort and unknown exits stay `NULL`.
- Open journal rows can show live P/L when matching live strategy and quotes are available.
- Stats include win rate, realised P/L, expectancy, premium capture, hold days, and group tables.

## Do Not

- Do not treat `trades.sqlite3` as source logic.
- Do not commit personal trading data or account numbers.
- Do not document manual `journal add` or `journal close` as current CLI behavior; `verify in code`.
- Do not infer IVR, exits, or realised P/L when source data is missing.
