# Testing and Validation

## Read this when

- Preparing handoff after any change.
- Changing tests, scanner output, risk, liquidity, journal, watchlist, monitor, or DXLink behavior.
- Deciding whether a live check is required or can be skipped with explanation.

## Documentation Boundary

Only document behavior confirmed in code, tests, or current CLI help.
If behavior is uncertain, mark it as `verify in code`.
Do not describe planned or desired behavior as current behavior.

## Baseline Validation

- Always run before committing, pushing, or handoff when code or docs in this repo change:
  - `.venv/bin/python -m pytest -q`
- If `.venv` is unavailable:
  - `python -m pytest -q`
- Do not claim tests passed unless the command actually ran and passed.
- **Small-slice PRs & delivery:** Break work into small, reviewable slices on feature branches with one PR per slice. Commit and push only after all required tests pass.
- **PR merge convention:** When merging a PR, verify the diff and tests, squash-merge, delete the branch, and leave a merge message (commit subject/body and PR comment) starting with `Neon Merge` summarizing what was verified and merged.
- **Full test coverage:** If a touched module or new slice does not have a complete deterministic test suite, build and include those tests as part of the slice.

## Browser Checks for Visual Changes

- Required whenever a slice changes dashboard UI, HTML, CSS, SVG charts, or client-side JavaScript.
- Verify the rendered page in a real browser against deterministic test/sample data (never exposing private account data):
  - Confirm initial render, layout, and responsive behavior without visual regressions.
  - Exercise interactive controls (tabs, filters, drawers, charts, modals, sorting) and confirm state updates cleanly.
  - Confirm zero uncaught page errors or console errors.
- Report the browser check steps and results alongside the `pytest` command output.

## Live CLI Smoke Checks

- For CLI or scanner-output changes, also run when credentials/network allow:
  - `.venv/bin/python tasty_checklist.py auth-check`
  - `.venv/bin/python tasty_checklist.py scan SPY --width auto`
  - `.venv/bin/python tasty_checklist.py monitor`
- For watchlist, liquidity, DXLink, or multi-symbol scan changes, also run:
  - `.venv/bin/python tasty_checklist.py scan-watchlist SPY QQQ IWM --max-symbols 3`

## Confirmed Help Checks

- Current help commands:
  - `.venv/bin/python tasty_checklist.py --help`
  - `.venv/bin/python tasty_checklist.py scan --help`
  - `.venv/bin/python tasty_checklist.py scan-watchlist --help`
  - `.venv/bin/python tasty_checklist.py monitor --help`

## Reporting

- Report every command run.
- If a live command cannot run, state the reason: missing credentials, network, account state, market data, or other exact failure.
- Keep live checks separate from deterministic pytest results.
- Add deterministic tests for risk, liquidity, PASS/BLOCK reasoning, output helpers, journal calculations, and mockable fallback behavior.

## Do Not

- Do not replace deterministic tests with live-only validation.
- Do not bypass required commands and imply they passed.
- Do not add dependencies for validation without explicit task scope.
