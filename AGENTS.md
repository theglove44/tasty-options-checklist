# tasty-options-checklist

- Purpose — Reviews option setups, portfolio limits, open trades, and local trade records.
- Setup — Create the virtual environment and install `.[dev]` as shown in `README.md`.
- Check — Run `.venv/bin/python -m pytest -q` after changes.
- Safety — This is a review tool, not an order-entry system; do not add live trading without explicit direction.
- Privacy — Keep `.env`, the SQLite journal, screenshots, and account history private.
- Details — Use `CLAUDE.md` and the relevant files under `docs/agent/` for detailed behaviour.
