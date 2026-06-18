# Historical Import Stage 6 Journal Audit

Stage 6 adds a read-only journal comparison command:

```bash
.venv/bin/python tasty_checklist.py history-journal-audit --debug
```

The command compares Stage 5 historical lifecycle match preview rows with existing journal `trades` rows. It reports where historical reconstruction agrees with the journal and where review is needed.

## What This Command Does

- Reads normalized historical fills and rebuilds Stage 4 lifecycle previews.
- Builds Stage 5 lifecycle match preview rows from those previews.
- Reads existing journal trades from `trades`.
- Conservatively compares historical lifecycle rows with journal rows by account, underlying, expiration, strategy, dates, and legs.
- Reports audit findings without changing any journal data.
- Labels historical cashflow as `history_audit_cashflow`.
- Labels journal P/L as `journal_realised_pnl`.
- Supports filters for `underlying`, `strategy`, `status`, and displayed row count.
- Prints audit counts and no-write confirmation with `--debug`.

## What This Deliberately Does Not Do

- Does not write to `trades`.
- Does not write to `trade_events`.
- Does not mutate existing journal data.
- Does not calculate official realised P/L.
- Does not overwrite journal `realised_pnl`.
- Does not create repair suggestions or import candidates.
- Does not change `sync-journal`, `journal`, `stats`, scanner, or monitor behavior.
- Does not force uncertain historical rows onto journal trades.

## Audit Status Meanings

- `MATCHED_TO_JOURNAL`: a historical lifecycle row conservatively matches one journal trade.
- `MISSING_FROM_JOURNAL`: a supported historical lifecycle row has no conservative journal match.
- `JOURNAL_ONLY`: a journal trade has no conservative historical lifecycle match.
- `CASHFLOW_MISMATCH`: the historical audit cashflow differs from the journal realised P/L.
- `STATUS_MISMATCH`: the history row implies open/closed state that differs from the journal status.
- `STRATEGY_MISMATCH`: the history row matches a journal trade by conservative non-strategy keys, but strategy labels differ.
- `POSSIBLE_ADJUSTMENT_REVIEW`: Stage 5 classified the historical row as a possible adjustment or roll.
- `LOW_CONFIDENCE_IGNORED`: the historical row is too uncertain to compare safely.

## Matching Rules

Matching is deliberately conservative. A candidate journal trade must have compatible:

- source account when both sides have one
- underlying symbol
- expiration
- opening date when both sides have one
- closing date when both sides have one
- leg shape when both sides have leg detail

The matcher prefers rows with matching legs, order-id references in journal metadata, matching open dates, and matching strategies. If multiple journal trades match with equal confidence, the command does not force a match and reports a low-confidence audit row instead.

Strategy, status, and cashflow are compared after a conservative candidate match is found. A mismatch is reported as an audit finding only; the journal row is not changed.

## Command Examples

Run the full audit:

```bash
.venv/bin/python tasty_checklist.py history-journal-audit --debug
```

Filter to one underlying:

```bash
.venv/bin/python tasty_checklist.py history-journal-audit --underlying SPX --debug
```

Filter to one strategy:

```bash
.venv/bin/python tasty_checklist.py history-journal-audit --strategy "put credit spread" --debug
```

Filter to one audit status:

```bash
.venv/bin/python tasty_checklist.py history-journal-audit --status MATCHED_TO_JOURNAL --debug
.venv/bin/python tasty_checklist.py history-journal-audit --status MISSING_FROM_JOURNAL --debug
```

Limit displayed rows:

```bash
.venv/bin/python tasty_checklist.py history-journal-audit --limit 50 --debug
```

## Example Output

```text
History Journal Audit
Historical match rows read: 133
Journal trades read: 30
Audit rows built: 163
Displayed: 50
No journal rows were changed.
No trade events were changed.

audit_id account underlying expiration history_strategy  journal_strategy  audit_status          history_open_time   journal_open_time history_close_time journal_close_time history_open_order history_close_order history_audit_cashflow journal_realised_pnl confidence reason
1        ACCT    SPY        2025-03-21 put credit spread put-credit-spread MATCHED_TO_JOURNAL   2025-03-03T15:31  2025-03-03T15:31  2025-03-04T15:31  2025-03-04T15:31  1001               1002                $56                    $56                  HIGH       conservative history lifecycle row matched existing journal trade
```

Debug output includes status counts and no-write confirmation:

```text
Historical match rows read: 133
Journal trades read: 30
Matched to journal: 0
Missing from journal: 119
Journal-only: 30
Cashflow mismatch: 0
Strategy mismatch: 0
Status mismatch: 0
Possible adjustment review: 1
Low confidence ignored: 13

Rows by audit status:
MATCHED_TO_JOURNAL: 0
MISSING_FROM_JOURNAL: 119
JOURNAL_ONLY: 30
CASHFLOW_MISMATCH: 0
STATUS_MISMATCH: 0
STRATEGY_MISMATCH: 0
POSSIBLE_ADJUSTMENT_REVIEW: 1
LOW_CONFIDENCE_IGNORED: 13
Displayed audit rows: 133
No journal rows were changed.
No trade events were changed.
```

## Known Limitations

- The audit does not infer official realised P/L from historical cashflow.
- The audit does not repair or import missing journal rows.
- Matching is date-level for journal timestamps because some journal rows store dates rather than precise execution times.
- Historical rows with low confidence are flagged but not forced into journal matches.
- Journal rows without reliable leg detail can only match when other conservative keys are strong enough.
- Current local data may show many `MISSING_FROM_JOURNAL` and `JOURNAL_ONLY` findings when historical preview rows and journal rows cover different date ranges.

## Recommended Stage 7 Scope

Stage 7 can produce explicit repair suggestions or manual import candidates from Stage 6 findings. It should remain read-only by default and require user confirmation before any mutation.

Recommended Stage 7 boundaries:

1. Generate proposed journal import candidates for selected `MISSING_FROM_JOURNAL` rows.
2. Generate proposed manual review notes for `POSSIBLE_ADJUSTMENT_REVIEW` rows.
3. Generate proposed corrections for cashflow, strategy, or status mismatches.
4. Require explicit user confirmation before writing `trades` or `trade_events`.
5. Include safety tests proving rejected suggestions do not mutate journal data.
