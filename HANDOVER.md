---
next_role: REVIEWER
current_issue: 493
current_pr: 700
integration_branch: agents/journal-source
issues: [490, 491, 492, 493, 494, 693, 694, 495, 695, 696]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #490: common journal source contract with the Sheet as default (PR #697, merged).
- #491: read the journal from the database with `DatabaseJournalSource` (PR #698, merged).
- #492: nightly run and MCP transaction list use the selected source (PR #699, merged).

## In progress

- **#493** (PR #700, `issue-493-journal-db-watchlist-leverage`): read watchlist and leverage inputs from the selected source using one pinned snapshot per daily run.

## Next step

- Review **PR #700** for **#493** as `REVIEWER`. Wait for GitHub CI to turn green before merging.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/journal-source`.
- Issue PRs target `agents/journal-source`, not the default branch; the reviewer closes issues manually after merging.
- Run `tests/test_runtime_guard.py` when imports of `local_source.py`, `watchlist_refresh.py` or `journal_source.py` change.
- Run `tests/test_run_status.py` when `run_steps` in `backend/daily.py` changes; its settings have no source, so read the source only inside the step that needs it.
