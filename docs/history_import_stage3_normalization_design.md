# Historical Import Stage 3 Normalization Design

Stage 3 should convert stored raw account-history rows into normalized candidate fills only. It must remain additive and auditable: candidate fills can be inspected and compared back to `raw_account_transactions`, but no existing journal trade rows should be changed.

## Instrument Decision

Decision date: 2026-06-12.

Use Option A for the first Stage 3 implementation:

- Normalize only standard equity/index option rows where the instrument can be identified and parsed with high confidence.
- Mark futures options as `UNSUPPORTED_INSTRUMENT`.
- Do not parse futures-option symbols with standard OCC/equity/index option assumptions.

Option B, deliberate futures-option support, should be a separate future scope. It needs separate symbol parsing, contract metadata, multiplier handling, and validation against tastytrade examples before any normalized rows are emitted.

The raw import has already produced rows with:

- `instrument-type: Future Option`
- `underlying-symbol` values such as `/ESU5`
- `symbol` values such as `./ESU5 EW4N5 250725P6410`

These rows must not be interpreted as standard OCC option symbols.

## Stage 3 Boundaries

Stage 3 must:

- Read from `raw_account_transactions`.
- Write normalized candidate fills to a new additive table only.
- Preserve a `raw_id` reference back to `raw_account_transactions`.
- Preserve unsupported rows with a clear status and reason.
- Avoid inventing values when parsing is uncertain.

Stage 3 must not:

- Write to `trades`.
- Write to `trade_events`.
- Calculate lifecycle P/L.
- Reconstruct strategies.
- Infer open/close lifecycle.
- Treat futures options as standard equity/index options.

## Candidate Fill Inputs

The normalizer should use only fields already present in raw rows, especially:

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
- fees and commission fields

If a field is missing or ambiguous, the candidate row should record that uncertainty instead of manufacturing a value.

## Suggested Statuses

Use explicit normalization status values that are useful for audit output, for example:

- `NORMALIZED`
- `UNSUPPORTED_INSTRUMENT`
- `UNSUPPORTED_TRANSACTION`
- `MISSING_REQUIRED_FIELD`
- `PARSE_UNCERTAIN`

The status should be accompanied by a short reason string so inspection commands can explain why a raw row was or was not normalized.

## Minimum Additive Schema

A Stage 3 candidate-fill table should include:

- candidate fill id
- `raw_id`
- source account
- source type
- instrument type
- symbol
- underlying symbol
- transaction subtype
- action
- execution timestamp, when present
- transaction date, when present
- order identifiers, when present
- leg count, when present
- quantity, when present and confidently parsed
- price, when present and confidently parsed
- value and net value, when present
- fees and commission data, when present
- normalization status
- normalization reason
- created timestamp

This table is an audit staging area, not the journal. It should be safe to rebuild from raw rows.

## Recommended Stage 3 Scope

1. Add a new normalized candidate fills table.
2. Add a normalizer that reads raw account-history rows and emits candidate rows.
3. Normalize standard equity/index option rows only when required fields are present and parsing is confident.
4. Mark futures options and other unsupported instruments as `UNSUPPORTED_INSTRUMENT`.
5. Add a compact inspection command for candidate fills.
6. Add tests covering standard option normalization, futures-option rejection, missing-field statuses, idempotence, and raw-row linkage.

Lifecycle reconstruction, trade grouping, P/L, strategy inference, and journal mutation remain out of scope until a later stage.
