# tasty-options-checklist

- Purpose — Reviews option setups, portfolio limits, open trades, and local trade records.
- Setup — Create the virtual environment and install `.[dev]` as shown in `README.md`.
- Workflow — Break work into small, manageable slices with a dedicated PR for each slice.
- Testing — Run `.venv/bin/python -m pytest -q` after changes, add or expand deterministic tests whenever coverage is missing, and include real browser checks for any visual/UI changes.
- Delivery — Commit and push each slice only after all relevant tests and checks pass.
- Merging — When merging a PR, squash-merge, delete the branch, and leave a merge message (commit message and PR comment) starting with `Neon Merge` summarizing what was verified and merged.
- Safety — This is a review tool, not an order-entry system; do not add live trading without explicit direction.
- Privacy — Keep `.env`, the SQLite journal, screenshots, and account history private.
- Details — Use `CLAUDE.md` and the relevant files under `docs/agent/` for detailed behaviour.
