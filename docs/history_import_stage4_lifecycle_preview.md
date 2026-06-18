# Historical Import Stage 4 Lifecycle Preview

Stage 4 adds a preview-only historical lifecycle reconstruction command:

```bash
.venv/bin/python tasty_checklist.py history-lifecycles-preview --debug
```

The command reads normalized candidate fills and builds order-level preview groups. It is an audit view, not a journal writer.

## What This Command Does

- Reads `normalized_history_fills` rows where `normalization_status = 'NORMALIZED'`.
- Groups fills by:
  - `source_account`
  - `order_id`
  - `executed_at`
  - `underlying_symbol`
  - `expiration`
- Infers an order-level `opened_or_closed` value:
  - all `OPEN` legs -> `OPEN`
  - all `CLOSE` legs -> `CLOSE`
  - mixed legs -> `MIXED`
- Shows order-level `gross_cashflow` and `net_cashflow` sums when all leg values are present.
- Marks each preview group with a confidence level and reason.
- Supports preview-only filters for `underlying`, `strategy_preview`, `order_id`, `confidence`, and displayed row count.
- Shows detailed leg-level inspection output for `--order-id` and displayed `LOW` confidence rows when `--debug` is enabled.

## What This Deliberately Does Not Do

- Does not write to `trades`.
- Does not write to `trade_events`.
- Does not calculate final official journal P/L.
- Does not match opening orders to closing orders.
- Does not reconstruct full trade lifecycles.
- Does not use unsupported futures-option rows.
- Does not use non-trade rows.
- Does not change `sync-journal`, `journal`, `stats`, scanner, or monitor behavior.

## Supported Preview Strategy Shapes

Stage 4 classifies clean order groups into:

- `single long call`
- `single long put`
- `single short call`
- `single short put`
- `put credit spread`
- `call credit spread`
- `put debit spread`
- `call debit spread`
- `iron condor`
- `iron fly`
- `unknown complex`

Classification is conservative. If the leg structure is not safely recognized, the preview remains `unknown complex`.

## Confidence Meanings

- `HIGH`: clean supported shape with consistent order fields and cashflow values.
- `MEDIUM`: supported shape, but some order-level cashflow values are missing.
- `LOW`: unknown complex structure, mixed open/close legs, missing group fields, or missing required leg fields.

## Command Examples

Preview all lifecycle order groups:

```bash
.venv/bin/python tasty_checklist.py history-lifecycles-preview --debug
```

Filter to one underlying:

```bash
.venv/bin/python tasty_checklist.py history-lifecycles-preview --underlying SPX
```

Limit displayed rows:

```bash
.venv/bin/python tasty_checklist.py history-lifecycles-preview --limit 50
```

Inspect low-confidence groups:

```bash
.venv/bin/python tasty_checklist.py history-lifecycles-preview --confidence LOW --debug
```

Filter to one strategy preview:

```bash
.venv/bin/python tasty_checklist.py history-lifecycles-preview --strategy "unknown complex" --debug
```

Inspect one broker order id with leg-level detail:

```bash
.venv/bin/python tasty_checklist.py history-lifecycles-preview --order-id 418050153 --debug
```

## Options

- `--underlying`: show only preview groups for one normalized underlying symbol.
- `--limit`: limit the number of preview groups displayed after filters.
- `--confidence`: show only preview groups with confidence `HIGH`, `MEDIUM`, or `LOW`.
- `--strategy`: show only preview groups with a strategy label such as `unknown complex`.
- `--order-id`: show only one broker order id and include detailed leg-level output.
- `--debug`: show filtered summary counts and detailed `LOW` confidence preview rows.

## Example Output

```text
History Lifecycles Preview
Normalized fill rows read: 273
Order groups built: 114
Displayed: 50
No journal rows were changed.

preview_id account opened_or_closed executed_at           underlying expiration strategy_preview   legs                              order_id gross_cashflow net_cashflow confidence reason
1          ACCT    OPEN             2025-03-03T15:31:00 SPY        2025-03-21 put credit spread  BUY 495P x1 / SELL 500P x1      1001     $90           $88          HIGH       clean two-leg vertical spread
```

Cashflow values are order-level sums only. They are not realised P/L.

Detailed order-id output includes the fields needed to inspect low-confidence rows:

```text
Order: 418050153
Underlying: CSCO
Opened/closed: MIXED
Confidence: LOW
Reason: mixed OPEN/CLOSE legs

Legs:
- SELL OPEN 69 put
- BUY OPEN 67.5 put
- SELL CLOSE 75 call
- BUY CLOSE 77.5 call

Gross cashflow: $110
Net cashflow: $106
No journal rows were changed.
```

## Recommended Stage 5 Scope

Stage 5 can match `OPEN` and `CLOSE` preview groups in audit mode only:

1. Match preview groups by account, underlying, expiration, strategy shape, strikes, and quantity.
2. Emit candidate lifecycle matches without writing journal rows.
3. Show unmatched opens, unmatched closes, unsupported instruments, and low-confidence groups.
4. Compare preview lifecycle output against existing `trades` rows.
5. Keep journal mutation disabled until lifecycle matching has been reviewed with real account examples.
