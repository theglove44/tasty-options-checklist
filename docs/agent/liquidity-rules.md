# Liquidity Rules

## Read this when

- Changing bid/ask quality, fill efficiency, liquidity tags, or strict liquidity behavior.
- Changing PASS, BLOCK, or PASS-BUT-SKINNY decisions affected by fill quality.
- Changing scanner output that explains liquidity or fill quality.

## Documentation Boundary

Only document behavior confirmed in code, tests, or current CLI help.
If behavior is uncertain, mark it as `verify in code`.
Do not describe planned or desired behavior as current behavior.

## Confirmed Leg Spread Grades

- `leg_spread_pct()` uses `(ask - bid) / mid`.
- Missing quote, missing bid/ask, or non-positive mid returns `None`.
- `leg_liquidity_grade()` maps:
  - `None` -> `ILLIQUID`
  - `<= 0.05` -> `EXCELLENT`
  - `<= 0.10` -> `GOOD`
  - `<= 0.20` -> `WIDE`
  - `> 0.20` -> `ILLIQUID`

## Confirmed Fill Quality

- Fill efficiency is `max(credit_natural, 0) / credit_mid`.
- Fill quality maps:
  - `>= 0.90` -> `EXCELLENT`
  - `>= 0.80` -> `GOOD`
  - `>= 0.70` -> `CAUTION`
  - below `0.70` or unknown -> `BAD`
- `candidate.bid_ask_spread_quality > 0.10` adds `wide market`.
- `scan` and `scan-watchlist` expose `--strict-liquidity`.

## Confirmed Blocking Rules

- Any `ILLIQUID` leg grade blocks the candidate and adds `[ILLIQUID]`.
- Fill efficiency below `0.70` blocks and adds `[BAD-FILL]`.
- Strict liquidity blocks when any leg spread is missing or above `0.15`.
- Strict liquidity blocks fill efficiency below `0.80`.
- Non-strict `CAUTION` fill can downgrade `PASS` to `PASS-BUT-SKINNY` and add `[WIDE]`.

## Do Not

- Do not document volume filters as implemented; `verify in code`.
- Do not document open-interest filters as implemented; `verify in code`.
- Do not document stale quote checks as implemented; `verify in code`.
- Do not document weekly-expiration liquidity blocking as implemented; `verify in code`.
- Do not remove liquidity blockers to make more candidates appear.
