---
next_role: WORKER
current_issue: 493
current_pr: null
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

- (none)

## Next step

- Implement **#493** as `WORKER`: read watchlist and leverage inputs from the selected source. With `journal_db` the nightly run has no watchlist yet and removes its stored results.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/journal-source`.
- Issue PRs target `agents/journal-source`, not the default branch; the reviewer closes issues manually after merging.
- Run `tests/test_runtime_guard.py` when imports of `local_source.py`, `watchlist_refresh.py` or `journal_source.py` change.
- Run `tests/test_run_status.py` when `run_steps` in `backend/daily.py` changes; its settings have no source, so read the source only inside the step that needs it.
