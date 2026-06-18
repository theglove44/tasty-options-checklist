# Historical Import Stage 5 Lifecycle Matches Preview

Stage 5 adds a preview-only lifecycle matching audit command:

```bash
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --debug
```

The command reads Stage 4 lifecycle preview groups built from normalized historical fills, then attempts to pair clean `OPEN` groups with compatible later `CLOSE` groups. It is an audit view only.

## What This Command Does

- Reads `normalized_history_fills` rows where `normalization_status = 'NORMALIZED'`.
- Uses the existing Stage 4 `history-lifecycles-preview` grouping and classification as input.
- Matches supported `OPEN` groups to compatible later `CLOSE` groups by:
  - `source_account`
  - underlying
  - expiration
  - open-equivalent strategy
  - strikes, option types, sides, and quantities
  - chronology, with the close time after the open time
- Inverts closing-leg sides into open-equivalent signatures before comparing legs.
- Supports vertical spreads, iron condors, iron flies, and single-leg long/short calls and puts.
- Shows unmatched opening and closing groups.
- Separates mixed `OPEN`/`CLOSE` orders as `POSSIBLE_ADJUSTMENT`.
- Shows `audit_net_cashflow` as an audit-only sum of matched opening and closing cashflows.
- Supports filters for `underlying`, `strategy`, `status`, `confidence`, `order_id`, and displayed row count.
- Shows lifecycle matching counts, status counts, and low-confidence reasons with `--debug`.
- Shows leg-level detail for rows involving one broker order id with `--order-id`.

## What This Deliberately Does Not Do

- Does not write to `trades`.
- Does not write to `trade_events`.
- Does not calculate official realised P/L.
- Does not mutate existing journal data.
- Does not compare matched preview rows against existing journal rows.
- Does not change `sync-journal`, `journal`, `stats`, scanner, or monitor behavior.
- Does not force unknown complex or mixed groups into clean lifecycle matches.

## Matching Rules

A clean match requires one `OPEN` preview group and one later `CLOSE` preview group with:

- the same account, underlying, and expiration
- the same open-equivalent strategy
- the same strikes and option types
- matching absolute leg quantities
- closing sides inverted relative to opening sides
- no better or conflicting compatible candidate

Supported clean examples:

- put credit spread open matched to the same put credit spread close
- call credit spread open matched to the same call credit spread close
- put or call debit spread open matched to the same debit spread close
- iron condor open matched to the same four-strike iron condor close
- iron fly open matched to the same center-strike iron fly close
- single long call/put open matched to the same option sold to close
- single short call/put open matched to the same option bought to close

Mixed orders remain separate. If one broker order contains both opening and closing legs in the same underlying and expiration, it is reported as `POSSIBLE_ADJUSTMENT`.

## Status Meanings

- `MATCHED`: one clean open group matched one clean later close group.
- `OPEN_UNMATCHED`: a clean open group has no compatible later close group.
- `CLOSE_UNMATCHED`: a clean close group has no compatible earlier open group.
- `POSSIBLE_ADJUSTMENT`: one order contains both opening and closing legs.
- `AMBIGUOUS`: more than one compatible candidate prevents a clean one-to-one match.
- `IGNORED_LOW_CONFIDENCE`: the group is not safe to match, usually because it is an unsupported shape, has mismatched leg quantities, or is missing required fields.

`--status OPEN_MATCHED` is accepted as an alias for `MATCHED`.

## Confidence Meanings

- `HIGH`: one clean open group matched one clean close group with order ids and cashflow values present.
- `MEDIUM`: supported audit row with incomplete metadata/cashflow, or a clean close-only shape that Stage 4 could not classify as an opening strategy.
- `LOW`: ambiguous, mixed, unknown complex, partial, or otherwise unsafe to match.

## Command Examples

Preview all lifecycle match audit rows:

```bash
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --debug
```

Filter to one underlying:

```bash
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --underlying SPX --debug
```

Filter to one strategy:

```bash
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --strategy "put credit spread" --debug
```

Filter to matched rows using the requested alias:

```bash
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --status OPEN_MATCHED --debug
```

Inspect one broker order id:

```bash
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --order-id 405211561 --debug
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --order-id 418050153 --debug
```

Inspect low-confidence rows:

```bash
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --confidence LOW --debug
```

Limit displayed rows:

```bash
.venv/bin/python tasty_checklist.py history-lifecycle-matches-preview --limit 50 --debug
```

## Example Output

```text
History Lifecycle Matches Preview
Normalized fill rows read: 273
Preview groups read: 114
Audit rows built: 72
Displayed: 50
No journal rows were changed.

Rows by status:
MATCHED: 42
OPEN_UNMATCHED: 62
CLOSE_UNMATCHED: 15
POSSIBLE_ADJUSTMENT: 1
AMBIGUOUS: 0
IGNORED_LOW_CONFIDENCE: 13

match_id account underlying expiration strategy          status  open_time           close_time          open_order_id close_order_id open_cashflow close_cashflow audit_net_cashflow confidence reason
1        ACCT    SPY        2025-03-21 put credit spread MATCHED 2025-03-03T15:31 2025-03-04T15:31 1001          1002           $88           -$32           $56                HIGH       one clean OPEN group matched one clean CLOSE group
```

`audit_net_cashflow` is not official journal realised P/L. It is only the preview audit sum for review.

Possible adjustment detail includes the mixed order legs:

```text
Match ID: 12
Open order: 418050153
Close order: 418050153
Open time: 2025-11-03T16:12:49.091000Z
Close time: 2025-11-03T16:12:49.091000Z
Underlying: CSCO
Expiration: 2025-11-21
Strategy: unknown complex
Status: POSSIBLE_ADJUSTMENT
Confidence: LOW
Reason: mixed OPEN/CLOSE legs; mixed opening and closing legs in one order

Legs:
- SELL OPEN 69 put
- BUY OPEN 67.5 put
- BUY CLOSE 62.5 put
- SELL CLOSE 60 put

Open cashflow: UNKNOWN
Close cashflow: UNKNOWN
Audit net cashflow: +$16
No journal rows were changed.
```

An order can still be ignored when Stage 4's shape label looks clean but Stage 5 finds a matching blocker. For example, order `405211561` contains a two-leg close group where quantities do not match:

```text
Status: IGNORED_LOW_CONFIDENCE
Confidence: LOW
Reason: not matchable: leg quantity mismatch prevents clean vertical matching: BUY CLOSE 635 put x2 / SELL CLOSE 632 put

Legs:
- BUY CLOSE 635 put x2
- SELL CLOSE 632 put
```

## Recommended Stage 6 Scope

Stage 6 can compare Stage 5 matched preview lifecycles against existing journal rows and produce an audit report. It should remain report-only until reviewed against real account examples.

Recommended Stage 6 checks:

1. Compare matched preview rows with existing `trades` rows by account, symbol, expiration, strategy, strikes, open date, and close date.
2. Report journal rows that appear missing from historical preview output.
3. Report preview lifecycles that appear missing from the journal.
4. Highlight mismatched cashflow, status, and P/L source fields without rewriting them.
5. Keep writes to `trades` and `trade_events` disabled unless a later stage explicitly scopes mutation and adds safety tests.
