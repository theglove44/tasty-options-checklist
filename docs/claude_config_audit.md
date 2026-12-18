# Claude Code configuration audit (December 2026)

On 2026-12-17 a prompt audit (`/claude-api prompt-audit`) checked the instructions that load into Claude Code sessions for this project, for Claude Opus 5.5. It covered this repo's `CLAUDE.md` and `AGENTS.md`, plus the user-level files that load in every project: `~/.claude/CLAUDE.md`, the shared `~/.agents/AGENTS.md` it imports, and the shared skills, commands and subagents. This note records what was found, what was fixed on 2026-12-17 and 2026-12-18, and what is still open.

## Fixed in this repo

| Finding | What was wrong | Fix | Where |
|---|---|---|---|
| F1 | `CLAUDE.md` listed `journal add`, `journal close` and `journal stats`, which the CLI no longer defines (argparse exits 2). `docs/agent/journal-rules.md` already said not to document them. | Replaced with `sync-journal`, `journal --open --show-ids`, `journal-set-exit TRADE_ID --exit-price`, and `stats`. | PR #16 |
| F6 | `CLAUDE.md` described only `tests/test_risk.py`; `tests/` now holds 16 test files. | Describes the whole `tests/` folder. | PR #16 |
| F8 | The order-submission rule had three different wordings: strict in `CLAUDE.md`, "without explicit direction" in `AGENTS.md`, and "unless explicitly requested with dedicated safety tests" in the scanner skill. | All three now say: do not add order submission or live trading. | PR #17, shared repo `3e41e93` |

Everything else `CLAUDE.md` names was checked and still exists: every listed class, function, constant, CLI flag, path, service and port.

## Fixed outside this repo

These live in the shared `theglove44/my-ai-files-SOT` repo (`~/.agents`), or in per-machine settings.

- **Scanner skill** (`tasty-options-scanner`): pointed at `/Users/office/...` on the MacBook as the main repo. It now names hivemind as the home (F2).
- **`/build-qa`**: its description invited Claude to start a costly multi-model pipeline for "any non-trivial implementation task". It now runs only when asked for by name (F3).
- **`/stage-updates`**: said "stage all updates", which contradicted "stage only the intended files", and ended in a half-finished assistant-voice line. It now stages only the files for the current piece of work (F5).
- **`~/.agents/AGENTS.md`**: the "under 150 words" cap became "keep routine replies short" (F9).
- **`~/.claude/CLAUDE.md` on hivemind**: Claude now hands only long reads to the Haiku `log-reader` and `Explore` subagents, and does quick lookups itself (F4). This file is per-machine and is not synced.
- **Broken skill links (F7)**: 17 skills and the `commit-and-push` command had been retired from the shared repo, but their shortcuts were left behind. These were removed on hivemind for Claude, Codex and Grok. `scripts/link-this-machine.sh` now prunes broken shortcuts into `~/.agents` on every run (shared repo `bf8eba4`).
- **Git identity**: pushes from hivemind were blocked by GitHub's email privacy setting. The global git email was set to the GitHub no-reply address on hivemind, mediaserver and openclaw-1. fleet-manager and stormbreaker already used it, and fleet-manager also got its missing `user.name`.

## Still open

1. **MacBook** (not reachable from hivemind):
   - Run `cd ~/.agents && git pull`, then `scripts/sync-fleet.sh`.
   - Check `git config --global user.email` and set the no-reply address if needed.
   - Optionally copy the F4 wording into its `~/.claude/CLAUDE.md`.
2. **`/build` command** (F10): it is hard-wired to the `chris-assistant` project but lives in the shared commands, so it appears in every project. It should move into that project's `.claude/commands/`.
3. **`/build-qa`** (F11):
   - It calls itself the "Sonnet orchestrator" but pins no model. Add `model: sonnet` to its frontmatter, or reword it.
   - It calls `/codex:review`, which isn't installed in every session.
4. **Minor `CLAUDE.md` gaps** (F12, F13):
   - It says "Python 3.11", but `pyproject.toml` allows 3.11 up to below 3.15, and hivemind's `.venv` runs 3.14.
   - The supporting-package list omits `tasty/stream_alerts.py`, `telegram_alerts.py`, `vix.py`, `other_trades/` and `journal/csv_evidence.py`.
5. **Scanner skill**: still says tests "usually live in `tests/test_risk.py`".

## Re-run when

Run the audit again after a new Claude model release, or after large changes to `CLAUDE.md`, the shared skills, or the CLI's commands.
