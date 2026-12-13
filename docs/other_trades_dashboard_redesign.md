# All Other Trades Dashboard Redesign — Slice Roadmap (Hybrid Approach)

This document tracks the incremental, small-PR rebuild of the **All Other Trades** dashboard (`other-dashboard`) using the hybrid architecture: modular backend extraction + new interactive Trade Lab workspace + optional forward data capture.

All slices follow the project's standing workflow:
- One small, reviewable PR per slice on its own branch.
- Full deterministic test suite (`pytest`) expanded for each slice and passing before commit and push.
- Real browser verification required for every slice that introduces visual/UI changes.
- Strictly read-only toward the broker (no live order entry) and private-data-safe (never commit `.env`, `trades.sqlite3`, screenshots, or account history).

## Slices

> **Status:** All slices (Slices 0–8B) are complete. Trade Lab is served on `/` (and `/workspace` alias) for `other-dashboard`, and the legacy inline performance UI has been retired from `tasty_checklist.py`.

### Slice 0 — Standing Workflow Instructions & Roadmap (Docs) *(Complete)*
- Document standing PR-slice, test-before-commit/push, test-suite completeness, and browser-check rules in `AGENTS.md`, `CLAUDE.md`, and `docs/agent/testing-and-validation.md`.
- Add this slice roadmap.

### Slice 1 — Extract `other_trades` Analytics Package & Parity Tests *(Complete)*
- Extract `other_trades_rows` (preserving deduplication and multi-order lifecycle reconciliation verbatim) and performance aggregation helpers out of `tasty_checklist.py` into a dedicated `tasty/other_trades/` package, keeping backwards-compatible re-exports in `tasty_checklist.py`.
- Add comprehensive parity tests confirming identical outputs against the existing `other_trades_performance_payload` and calendar builders.

### Slice 2 — Read-Only Trade-Facts, Trade-Detail & Verified Fee-Matching APIs *(Complete)*
- Add read-only, token-protected endpoints in `tasty/dashboard_server.py`:
  - `GET /api/other/facts` (flat derived trade facts for fast client-side slicing/cross-filtering)
  - `GET /api/other/trades/<id>` (legs from `legs_json`, `trade_events` timeline, matched fills/fees, notes, tags, P/L derivation)
  - `GET /api/other/account` (account balance snapshots + coverage metadata)
- Implement verified fill-to-trade fee attribution from `normalized_history_fills` (`commission`, `clearing_fees`, `regulatory_fees`, `proprietary_index_option_fees`), explicitly distinguishing **Gross P/L** vs **After-Cost P/L** and reporting match coverage.
- Fix VIX entry-regime timing to use prior-close VIX for entry context (avoiding same-day close lookahead) while keeping hold-period VIX range as a stress metric.
- Full unit and HTTP server tests.


The served All Other Trades dashboard uses its existing `X-Dashboard-Token` header for these GET requests. Facts return the selected dashboard rows under `trades`. Detail returns the corresponding facts with parsed legs, the journal event timeline, fills and P/L source; IDs outside the selected rows return 404. Account returns daily snapshots for the selected or uniquely identified account and covered/eligible counts. The known-P/L denominator is closed or expired rows, fee coverage counts those with known gross P/L, and risk and VIX coverage count all selected rows.

Fee verification uses the explicit account and opening/closing order references recorded by history backfill, exact signed leg quantities, fill timestamps and reconciled gross cashflows. It leaves rows with ambiguous ownership, missing history, settlements, or roll chains without a separable opening and closing order set unmatched. A verified fill set with missing fee amounts is labelled `fees_incomplete`. Both cases leave after-cost P/L blank. R-multiple and percentage return on risk use gross P/L.

Entry VIX uses the most recent cached close strictly before entry, up to four calendar days back. The hold-period high and low use cached daily highs/lows from entry through close, or through today for active trades. These describe the observed daily range, including the entry and exit days, and the observation count indicates the available sample. Legacy performance and calendar payloads retain their original VIX convention.

### Slice 3 — Modular Frontend Shell, Global Filters & Trade Detail Drawer *(Complete · Visual — browser-checked)*
- Serve zero-build static ES modules + SVG charts for the redesigned workspace (keeping the legacy view accessible until parity is complete).
- Ship **Overview** as the default analytical landing view, a **Global URL-synced Filter Bar** driving every tab, a **Data Health / Coverage strip**, and the slide-over **Trade Detail Drawer** reachable from calendar cells, charts, and the journal table.
- Automated tests + real browser checks.

### Slice 4 — Exit Management & Normalized Returns *(Complete · Visual — browser-checked)*
- Add **Exit Management** charts (profit-capture distribution by strategy, early close vs expiry vs loss breakdown, capture vs hold days).
- Add **Normalized Returns** (R-multiples, return-on-risk distribution, P/L per day held) and surface verified Gross vs After-Cost P/L & fee drag.
- Automated tests + real browser checks.

### Slice 5 — 2D Pivot Explorer & Cross-Filtering *(Complete · Visual — browser-checked)*
- Add the **Explore** tab with a 2D pivot heatmap (any two of Strategy, DTE, prior-close VIX, weekday, hold bucket, tag, symbol) with sample-size shading, click-to-cross-filter, and bootstrap confidence intervals on expectancy and profit factor.
- Automated tests + real browser checks.

### Slice 6 — Roll-Chain Anatomy, Rolling Expectancy & Account/Exposure Risk *(Complete · Visual — browser-checked)*
- Add roll-chain comparison ("rolled vs took-the-loss" and P/L per adjustment from `trade_events`).
- Add rolling 30-trade expectancy & win rate (edge-decay monitor) and behavioral checks (post-loss sizing, entry hour from `executed_at`).
- Add **Risk & Account** view comparing cumulative realised P/L vs `account_balance_snapshots` NLV, drawdown duration/recovery, and open exposure concentration by symbol, expiry week, and directional bias.
- Automated tests + real browser checks.

### Slice 7 — Forward Market-Context & Daily Mark Capture (Data Track) *(Complete)*
- Populate `ivr_entry`, `underlying_price_entry`, and `underlying_price_exit` during existing scan/monitor/journal flows (read-only toward broker).
- Add a `trade_marks` table to record end-of-day marks for open trades, laying the foundation for MAE/MFE and path-aware exit analysis.
- Full deterministic unit tests with mocked market data.

### Slice 8A — Rule Simulator & Parity Verification *(Complete · Visual — browser-checked)*
- Added the **Historical Rule Simulator** ("exclude trades matching X" and recompute equity, drawdown, and profit factor on actual past trades).
- Added the **Reports** tab with Close-Month Summary Grid, Year-over-Year Comparison & P&L Bridge, and printable HTML/Markdown report modal.
- Full test suite + real browser checks.

### Slice 8B — Cutover to `/` & Legacy Retirement *(Complete · Visual — browser-checked)*
- Cut over `/` on `other-dashboard` to serve Trade Lab directly (keeping `/workspace` as a bookmark alias and `/workspace/assets/*` for static assets, while leaving the SPX/RUT 0DTE dashboard on port 8765 untouched).
- Removed the `"Legacy view"` link from Trade Lab and retired `/legacy` (returns 404).
- Retired the legacy inline performance CSS/JS/HTML (`OTHER_PERFORMANCE_CSS`, `OTHER_PERFORMANCE_SCRIPT`, `render_other_trades_performance_html`, `render_other_trades_projection_html`) from `tasty_checklist.py` while keeping all backend analytics and report builders intact.
- Full test suite + real browser checks.
