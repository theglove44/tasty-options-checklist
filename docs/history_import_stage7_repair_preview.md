# Historical Import Stage 7 Suggestion Preview

Stage 7 adds a read-only suggestion command based on Stage 6 journal audit findings:

```bash
.venv/bin/python tasty_checklist.py history-journal-repair-preview --debug
```

The command rebuilds the existing staged history pipeline through the Stage 6 audit, then converts each audit finding into an explicit suggestion. It does not apply any suggestion.

## What This Command Does

- Uses normalized fills, lifecycle previews, lifecycle match previews, and Stage 6 journal audit findings.
- Produces one stable, display-only `suggestion_id` per source candidate.
- Builds `suggestion_id` values from a deterministic 12-character source hash, not from display order.
- Previews high-confidence journal candidates for complete historical lifecycles missing from the journal.
- Identifies existing journal rows that require manual review.
- Separates possible adjustment or roll findings from ordinary mismatches.
- Explicitly recommends no action for uncertain or already-clean findings.
- Labels historical cashflow as `history_audit_cashflow`.
- Uses a compact default table for safe multi-suggestion review.
- Supports filters for suggestion ID, action, underlying, confidence, and displayed row count.
- Shows full evidence and current Stage 8 apply eligibility when one suggestion ID is selected.
- Prints suggestion counts and no-mutation confirmation with `--debug`.

## What This Deliberately Does Not Do

- Does not write to `trades`.
- Does not write to `trade_events`.
- Does not mutate existing journal data.
- Does not insert historical trades.
- Does not repair existing journal rows.
- Does not create adjustment or roll events.
- Does not calculate or overwrite official realised P/L.
- Does not treat `history_audit_cashflow` as official realised P/L.
- Does not change scanner, monitor, `sync-journal`, journal, or stats behavior.
- Does not itself apply suggestions; Stage 8 provides the separate guarded `history-journal-apply` command.

Every run prints:

```text
No journal rows were changed.
No trade events were changed.
No repair actions were applied.
```

## Suggestion Action Meanings

- `CREATE_CANDIDATE`: a complete closed historical lifecycle is missing from the journal and has enough evidence to preview a high-confidence candidate. The candidate is not inserted.
- `REVIEW_EXISTING`: an existing journal row has a mismatch or has no conservative historical match. Review it manually; no fields are edited.
- `REVIEW_ADJUSTMENT`: Stage 6 identified a possible adjustment or roll. Review historical orders and legs manually; no trade event or adjustment P/L is created.
- `IGNORE_LOW_CONFIDENCE`: evidence is low-confidence, unknown-complex, ambiguous, or incomplete. No action is recommended.
- `NO_ACTION`: history and the existing journal row agree. No action is recommended.

## Confidence Meanings

- `HIGH`: the suggestion has complete account, underlying, expiration, recognized strategy, opening and closing timestamps, opening and closing broker order IDs, preserved legs, and internally consistent opening, closing, and audit cashflows, or Stage 6 already confirmed a high-confidence clean match.
- `MEDIUM`: a real journal discrepancy exists, but it requires human review rather than a candidate import.
- `LOW`: the finding is an adjustment, unknown-complex structure, ambiguous row, or otherwise lacks evidence required for a safe candidate.

Confidence describes the suggestion evidence. It is not permission to mutate journal data.

## Command Examples

Run the full preview:

```bash
.venv/bin/python tasty_checklist.py history-journal-repair-preview --debug
```

Filter by action:

```bash
.venv/bin/python tasty_checklist.py history-journal-repair-preview --action CREATE_CANDIDATE
.venv/bin/python tasty_checklist.py history-journal-repair-preview --action REVIEW_EXISTING --debug
.venv/bin/python tasty_checklist.py history-journal-repair-preview --action REVIEW_ADJUSTMENT --debug
```

Inspect one suggestion in full:

```bash
.venv/bin/python tasty_checklist.py history-journal-repair-preview --suggestion-id SUG-A1B2C3D4E5F6 --debug
```

Filter by underlying or confidence:

```bash
.venv/bin/python tasty_checklist.py history-journal-repair-preview --underlying SPX --debug
.venv/bin/python tasty_checklist.py history-journal-repair-preview --confidence HIGH --debug
```

Limit displayed suggestions:

```bash
.venv/bin/python tasty_checklist.py history-journal-repair-preview --limit 50 --debug
```

## Example Output

```text
History Journal Suggestion Preview
Stage 6 audit findings read: 163
Suggestions built: 163
Displayed: 50
No journal rows were changed.
No trade events were changed.
No repair actions were applied.

suggestion_id action           confidence underlying expiration strategy          history_audit_cashflow journal_status short_next_step
SUG-A1B2C3D4E5F6 CREATE_CANDIDATE HIGH       SPY        2025-03-21 put credit spread  +$56                   CLOSED         Dry-run apply by suggestion ID
```

The compact table deliberately omits long reasons, full next-step text, timestamps, and order IDs. Use `--suggestion-id` for those fields.

The detailed view includes account, timestamps, broker order IDs, opening/closing/audit cashflows, journal match fields, full reason, full suggested next step, legs, and current Stage 8 apply eligibility.

Debug output includes full suggestion counts before display filters:

```text
Repair suggestions read: 163
CREATE_CANDIDATE: 84
REVIEW_EXISTING: 30
REVIEW_ADJUSTMENT: 1
IGNORE_LOW_CONFIDENCE: 13
NO_ACTION: 35
High confidence: 119
Medium confidence: 30
Low confidence: 14
Displayed suggestions: 50
No journal rows were changed.
No trade events were changed.
No repair actions were applied.
```

The counts above are illustrative. Current counts depend on the local normalized history and journal database.

## Known Limitations

- Suggestion IDs are deterministic source-hash IDs. They do not depend on display order, filters, row limits, or the current `CREATE_CANDIDATE` count.
- A suggestion ID can change if the underlying staged history source fields change, such as account, underlying, expiration, strategy, order IDs, timestamps, or preserved legs.
- `CREATE_CANDIDATE` is limited to complete closed lifecycles. Incomplete or open-only historical rows are not promoted to candidates.
- Candidate rows contain audit evidence only; they do not invent strikes, risk, official realised P/L, or missing journal fields.
- A Stage 6 mismatch remains a review suggestion even when its cause appears obvious.
- Possible adjustments and rolls remain low-confidence manual review items.
- The command rebuilds staged previews from current normalized fills; it does not persist suggestions.

## Stage 8

The separate `history-journal-apply` command can dry-run or explicitly apply one selected high-confidence `CREATE_CANDIDATE`. See `docs/history_import_stage8_manual_apply.md`.
