# Historical Import Stage 2 Raw Import

Stage 2 adds raw tastytrade account-history storage and minimal CLI access. It is intentionally additive and does not normalize fills or reconstruct trades.

## What Was Added

- A new SQLite table, `raw_account_transactions`, managed by `journal/db.py::init_db()`.
- Unique raw-row storage keyed by `(source_account, source_type, raw_hash)`.
- Raw SHA256 hashing from deterministic JSON:
  - sorted keys
  - compact separators
  - no Python object repr strings as the hash input
- Small database helpers:
  - `upsert_raw_account_transaction(...)`
  - `list_raw_account_transactions(...)`
- A new `tasty/history.py` helper around `account.get_history(...)`.
- Two CLI commands:
  - `history-import`
  - `history-raw`

## Commands

Fetch and store raw account-history transactions:

```bash
.venv/bin/python tasty_checklist.py history-import --start-date 2025-01-01 --end-date 2025-12-31
```

Fetch only, without writing:

```bash
.venv/bin/python tasty_checklist.py history-import --start-date 2025-01-01 --end-date 2025-12-31 --dry-run
```

Limit fetched rows:

```bash
.venv/bin/python tasty_checklist.py history-import --start-date 2025-01-01 --end-date 2025-12-31 --limit 50
```

Inspect stored raw rows:

```bash
.venv/bin/python tasty_checklist.py history-raw --limit 20
```

Filter inspection by account or normalization status:

```bash
.venv/bin/python tasty_checklist.py history-raw --account ACCOUNT_NUMBER --status RAW
```

## What This Stage Deliberately Does Not Do

- Does not normalize raw transactions into fills.
- Does not reconstruct trade lifecycles.
- Does not calculate realised P/L.
- Does not infer open/close trade intent.
- Does not parse rolls, adjustments, assignments, expirations, or order chains.
- Does not write to `trades`.
- Does not write to `trade_events`.
- Does not alter `sync-journal`, `journal`, `stats`, scanner, or monitor behavior.

## Raw Storage Notes

Stored rows include:

- source account
- source type, currently `account_history`
- optional external transaction/order identifier when visible in the SDK payload
- transaction time when visible
- requested import date range
- page offset used during fetching
- fetch timestamp
- deterministic raw JSON
- deterministic SHA256 raw hash
- normalization status, initially `RAW`

The raw JSON is the SDK transaction object converted to JSON-compatible data, using Pydantic JSON dumping when available.

## Known Limitations

- This uses `account.get_history(...)` only. Order-history and order-chain import are not included yet.
- Pagination is explicit by page offset and stops on a short page or the `--limit` cap.
- The SDK returns typed transaction objects, not raw HTTP response bodies.
- Stable external IDs depend on fields exposed by the SDK payload.
- No fees, assignments, expirations, exercises, or complex order relationships are interpreted yet.
- Timezone ordering is preserved as stored string data but not used for lifecycle reconstruction.

## Recommended Stage 3 Scope

Stage 3 should normalize stored raw rows into candidate fill records without mutating journal rows. The instrument boundary is documented in `docs/history_import_stage3_normalization_design.md`: normalize standard equity/index options first and mark futures options as `UNSUPPORTED_INSTRUMENT`.

1. Add a separate normalized fills table.
2. Parse only transaction action/quantity/price/symbol/time fields that are present and confidently understood.
3. Preserve links back to `raw_account_transactions.raw_id`.
4. Mark unsupported transaction and instrument types explicitly.
5. Add audit output comparing raw rows to candidate fills.
6. Keep `trades` and `trade_events` untouched until reconstruction can be reviewed safely.
