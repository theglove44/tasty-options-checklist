# Historical Import Stage 3 Normalized Fills

Stage 3 adds an additive normalized-fill layer for raw tastytrade account-history rows. It converts each raw row into one audit candidate row in `normalized_history_fills`.

This stage still does not update the journal.

## What Was Added

- A new SQLite table, `normalized_history_fills`, managed by `journal/db.py::init_db()`.
- A unique raw-row link on `raw_id`, so normalization is idempotent.
- Database helpers:
  - `upsert_normalized_history_fill(...)`
  - `list_normalized_history_fills(...)`
- A conservative normalizer in `tasty/history_normalization.py`.
- Two CLI commands:
  - `history-normalize`
  - `history-fills`

## Commands

Normalize the default batch of 100 RAW rows into candidate fills:

```bash
.venv/bin/python tasty_checklist.py history-normalize
```

Normalize an explicit test batch:

```bash
.venv/bin/python tasty_checklist.py history-normalize --limit 100 --debug
```

Normalize every RAW row:

```bash
.venv/bin/python tasty_checklist.py history-normalize --all --debug
```

Normalize raw rows for one account:

```bash
.venv/bin/python tasty_checklist.py history-normalize --account ACCOUNT_NUMBER --all --debug
```

Inspect normalized candidate rows:

```bash
.venv/bin/python tasty_checklist.py history-fills --limit 50
```

Filter inspection by account or status:

```bash
.venv/bin/python tasty_checklist.py history-fills --account ACCOUNT_NUMBER --status NORMALIZED
```

## Status Meanings

- `NORMALIZED`: standard equity/index option trade row parsed into a candidate fill.
- `UNSUPPORTED_INSTRUMENT`: trade row for an instrument outside Stage 3 support, including futures options.
- `NON_TRADE`: account-history row whose `transaction-type` is not `Trade`, such as money movement.
- `UNPARSEABLE_SYMBOL`: trade row with a standard option instrument type but an unsupported symbol format.
- `MISSING_REQUIRED_FIELD`: trade row missing a required field such as `transaction-type`, `instrument-type`, `symbol`, supported open/close action, `quantity`, `price`, or execution/transaction date.

Each row also stores `normalization_reason` for audit output.

## Supported Instruments

Stage 3 supports standard equity/index option rows only when the symbol can be parsed confidently.

The normalizer uses:

- `instrument-type`
- `symbol`
- `underlying-symbol`
- `transaction-sub-type`
- `action`
- `executed-at`
- `transaction-date`
- `order-id`
- `ext-global-order-number`
- `leg-count`
- `quantity`
- `price`
- `value`
- `net-value`
- commission and fee fields

## Unsupported Instruments

Futures options are deliberately unsupported in Stage 3. Rows with values such as:

```text
instrument-type: Future Option
underlying-symbol: /ESU5
symbol: ./ESU5 EW4N5 250725P6410
```

are stored as `UNSUPPORTED_INSTRUMENT`. They are not parsed with OCC equity/index option assumptions.

Equity/stock rows are also unsupported in this stage unless a future stage adds a deliberate safe path.

## Why This Does Not Update the Journal

`normalized_history_fills` is an audit staging table. It preserves one candidate row per raw transaction and links back to `raw_account_transactions.raw_id`.

This stage does not:

- Write to `trades`.
- Write to `trade_events`.
- Calculate realised P/L.
- Group legs into strategies.
- Match opens and closes.
- Reconstruct trade lifecycles.
- Infer missing prices, quantities, or timestamps.

The existing `sync-journal`, `journal`, `stats`, scanner, and monitor behavior is unchanged.

## Recommended Stage 4 Scope

Stage 4 can attempt lifecycle reconstruction in preview/audit mode only:

1. Read `normalized_history_fills` rows with status `NORMALIZED`.
2. Group candidate fills by account, order id, underlying, expiration, and time window.
3. Produce preview lifecycle candidates without writing to `trades` or `trade_events`.
4. Show unmatched opens, unmatched closes, unsupported instruments, and parse gaps explicitly.
5. Compare preview output against existing journal rows before any journal mutation is considered.
