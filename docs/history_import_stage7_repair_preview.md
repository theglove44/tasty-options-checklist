# Historical Import Stage 7 Suggestion Preview

Stage 7 adds a read-only suggestion command based on Stage 6 journal audit findings:

```bash
.venv/bin/python tasty_checklist.py history-journal-repair-preview --debug
```

The command rebuilds the existing staged history pipeline through the Stage 6 audit, then converts each audit finding into an explicit suggestion. It does not apply any suggestion.

## What This Command Does

- Uses normalized fills, lifecycle previews, lifecycle match previews, and Stage 6 journal audit findings.
- Produces one stable, display-only `suggestion_id` per current audit row.
- Previews high-confidence journal candidates for complete historical lifecycles missing from the journal.
- Identifies existing journal rows that require manual review.
- Separates possible adjustment or roll findings from ordinary mismatches.
- Explicitly recommends no action for uncertain or already-clean findings.
- Labels historical cashflow as `history_audit_cashflow`.
- Supports filters for action, underlying, confidence, and displayed row count.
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
- Does not implement a Stage 8 apply command.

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

- `HIGH`: the suggestion has complete account, underlying, expiration, recognized strategy, opening and closing timestamps, opening and closing broker order IDs, and `history_audit_cashflow`, or Stage 6 already confirmed a high-confidence clean match.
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
.venv/bin/python tasty_checklist.py history-journal-repair-preview --action CREATE_CANDIDATE --debug
.venv/bin/python tasty_checklist.py history-journal-repair-preview --action REVIEW_EXISTING --debug
.venv/bin/python tasty_checklist.py history-journal-repair-preview --action REVIEW_ADJUSTMENT --debug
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

suggestion_id action           confidence account underlying expiration strategy          history_open_time   history_close_time  history_open_order history_close_order history_audit_cashflow journal_trade_id journal_status reason                                                        suggested_next_step
SUG-000001   CREATE_CANDIDATE HIGH       ACCT    SPY        2025-03-21 put credit spread 2025-03-03T15:31  2025-03-04T15:31   1001               1002                $56                                        CLOSED         complete high-confidence historical lifecycle is missing... Review this candidate and retain its suggestion_id...
```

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

- Suggestion IDs are deterministic for the current ordered Stage 6 audit but can change when source history or journal rows change.
- `CREATE_CANDIDATE` is limited to complete closed lifecycles. Incomplete or open-only historical rows are not promoted to candidates.
- Candidate rows contain audit evidence only; they do not invent strikes, risk, official realised P/L, or missing journal fields.
- A Stage 6 mismatch remains a review suggestion even when its cause appears obvious.
- Possible adjustments and rolls remain low-confidence manual review items.
- The command rebuilds staged previews from current normalized fills; it does not persist suggestions.

## Recommended Stage 8 Scope

Stage 8 may add an explicit guarded manual apply command for selected high-confidence `CREATE_CANDIDATE` suggestions only.

It should:

1. Require one exact `suggestion_id`.
2. Require an explicit confirmation flag.
3. Rebuild and revalidate the selected suggestion immediately before applying it.
4. Reject non-`CREATE_CANDIDATE` and non-`HIGH` suggestions.
5. Show the exact proposed journal row before mutation.
6. Never calculate or overwrite official realised P/L from `history_audit_cashflow`.
7. Add transaction, duplicate-detection, rejection, and no-partial-write tests.

Stage 8 is not implemented by Stage 7.
