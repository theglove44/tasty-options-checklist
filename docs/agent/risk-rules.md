# Risk Rules

## Read this when

- Changing max risk, account risk, portfolio risk, position limits, or delta guardrails.
- Changing candidate selection, auto width, or PASS/BLOCK/PASS-BUT-SKINNY thresholds.
- Changing monitor risk calculations for grouped open strategies.

## Documentation Boundary

Only document behavior confirmed in code, tests, or current CLI help.
If behavior is uncertain, mark it as `verify in code`.
Do not describe planned or desired behavior as current behavior.

## Confirmed Settings

- Defaults from `Settings` and `.env.example`:
  - `TRADING_NET_LIQ=25000`
  - `MAX_PORTFOLIO_RISK_PCT=0.20`
  - `MAX_TRADE_RISK_PCT=0.02`
  - `MAX_ABS_DELTA_EXPOSURE=250`
  - `MAX_OPEN_POSITIONS=8`
  - `MAX_CONTRACTS=1`

## Confirmed Candidate Risk

- Contract multiplier is `100`.
- Candidate max width is the larger call-side or put-side width.
- Candidate max risk is `max(max_width - credit_mid, 0) * 100 * quantity`.
- Iron condor risk uses one side width, not combined put plus call width.
- Candidate delta exposure sums `quantity * delta * 100 * candidate quantity`.
- Auto width tests `[1.0, 2.0, 3.0, 5.0]`.
- Auto width keeps candidates that fit per-trade risk and selects the widest passing width per strategy.

## Confirmed Decision Rules

- Risk blocks when:
  - portfolio health is `BLOCK NEW RISK`
  - quantity exceeds `MAX_CONTRACTS`
  - candidate max risk exceeds net liq times max trade risk percent
  - open risk plus candidate risk exceeds net liq times max portfolio risk percent
  - absolute candidate delta exposure exceeds max absolute delta exposure
  - adding one position exceeds max open positions
  - live mid credit or natural credit is not positive
- Entry quality blocks when credit/width is below `0.10`.
- Entry quality is `PASS-BUT-SKINNY` when credit/width is below `0.15`.
- Entry quality is `PASS` at `0.15` credit/width or better, before liquidity adjustments.

## Do Not

- Do not silently change risk formulas.
- Do not document broker margin, assignment, or order buying-power formulas as implemented; `verify in code`.
- Do not treat undefined-risk positions as having a calculated max loss unless code provides one.
- Do not add order submission or execution behavior.
