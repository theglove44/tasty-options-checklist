# Historical Import Stage 8 Guarded Manual Apply

Stage 8 adds an explicit single-suggestion journal apply command:

```bash
.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id SUG-A1B2C3D4E5F6
```

The command rebuilds the current Stage 4–7 pipeline, finds one requested suggestion, revalidates it, and previews the exact journal candidate. It writes only when `--confirm` is supplied.

## Why It Is Guarded

Historical reconstruction is audit evidence, not broker order entry and not official realised P/L. The command therefore requires:

- one exact stable suggestion ID
- action `CREATE_CANDIDATE`
- confidence `HIGH`
- no existing journal match
- complete account, underlying, expiration, strategy, timestamps, and order IDs
- preserved option legs with safe whole-number quantities
- internally consistent opening, closing, and audit cashflows
- an explicit `--confirm` flag before insertion

There is no bulk mode and no `--force` option.

## Dry-Run Behavior

Dry run is the default:

```bash
.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id SUG-A1B2C3D4E5F6
```

It shows the selected suggestion and proposed journal fields, including the generated trade ID, strikes, cashflows, and the fact that official realised P/L remains unknown.

It always prints:

```text
DRY RUN ONLY
No journal rows were changed.
No trade events were changed.
```

## Confirmed Apply Behavior

To create the journal candidate:

```bash
.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id SUG-A1B2C3D4E5F6 --confirm
```

A successful apply:

- inserts exactly one `trades` row
- writes no `trade_events`
- preserves the historical opening leg shape
- stores consistent opening and closing cashflows
- leaves `realised_pnl` null
- sets `realised_pnl_source` to `UNKNOWN`
- adds `[HISTORY-IMPORT]` and `[STAGE8]` tags
- records the suggestion ID, source hash, and broker order IDs in source metadata
- records this note:

```text
Imported from tastytrade historical account history via guarded Stage 8 apply. Source: history-journal-apply suggestion SUGGESTION_ID.
```

Success output includes:

```text
History Journal Apply — CONFIRMED
Created journal trade: TRADE_ID
Journal rows changed: 1
Trade events changed: 0
```

## Allowed Suggestions

Only `CREATE_CANDIDATE` suggestions with `HIGH` confidence can be applied.

The candidate must still pass current validation when the command runs. A suggestion can be refused if the journal or normalized history changed after its preview.

## Refused Suggestions

The command refuses:

- missing or unknown suggestion IDs
- `REVIEW_EXISTING`
- `REVIEW_ADJUSTMENT`
- `IGNORE_LOW_CONFIDENCE`
- `NO_ACTION`
- any confidence other than `HIGH`
- suggestions already matched to a journal trade
- missing or inconsistent cashflows
- missing or incompatible legs
- invalid timestamps, expiration, or quantities
- likely duplicate historical imports

Refusal does not change journal rows or trade events.

## Duplicate Prevention

Each candidate receives a stable suggestion ID and source hash built from:

- source account
- underlying
- expiration
- normalized strategy
- open and close timestamps
- open and close broker order IDs
- canonical opening legs

The displayed `suggestion_id` has the format `SUG-<12-character hash>`, for example `SUG-A1B2C3D4E5F6`. It is not positional and does not depend on display order, filters, row limits, or the current `CREATE_CANDIDATE` count.

The full source hash is stored in the trade ID and tags. Before insertion, the command also compares the same source fields and legs against existing journal rows. The insert itself is insert-only and protected by the unique trade ID.

A duplicate apply prints:

```text
Refused: matching historical import candidate already exists in journal.
No journal rows were changed.
No trade events were changed.
```

## Examples

Review candidates in a compact table:

```bash
.venv/bin/python tasty_checklist.py history-journal-repair-preview --action CREATE_CANDIDATE
```

Inspect one candidate's full evidence and apply eligibility:

```bash
.venv/bin/python tasty_checklist.py history-journal-repair-preview --suggestion-id SUG-A1B2C3D4E5F6 --debug
```

Dry-run one stable suggestion:

```bash
.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id SUG-A1B2C3D4E5F6
```

Show source hash and preserved leg payload:

```bash
.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id SUG-A1B2C3D4E5F6 --debug
```

Confirm one candidate:

```bash
.venv/bin/python tasty_checklist.py history-journal-apply --suggestion-id SUG-A1B2C3D4E5F6 --confirm
```

## Known Limitations

- Suggestion IDs are stable source-hash IDs, but can change if the underlying staged source fields change.
- Stage 8 applies complete closed lifecycle candidates only.
- Individual leg execution prices are not reconstructed; leg shape and aggregate cashflows are preserved.
- Max risk and max profit remain unknown because Stage 8 does not invent them.
- `history_audit_cashflow` is retained in the note for audit context but is not written as official realised P/L.
- No trade events are created.
- There is no bulk apply or force override.

## Recommended Stage 9 Scope

Stage 9 can add read-only review tooling for previously applied historical imports and a batch plan generator that never writes by default.

Potential scope:

1. List Stage 8 imports by source hash, suggestion ID, account, date, and symbol.
2. Re-audit applied rows against current normalized history.
3. Flag source changes, missing evidence, or possible duplicates.
4. Generate a batch plan for review without applying it.
5. Keep any future batch mutation behind separate explicit confirmation and transaction safeguards.

Stage 9 is not implemented here.
