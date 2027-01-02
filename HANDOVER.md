---
next_role: REVIEWER
current_issue: 492
current_pr: 699
integration_branch: agents/journal-source
issues: [490, 491, 492, 493, 494, 693, 694, 495, 695, 696]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #490: common journal source contract with the Sheet as default (PR #697, merged).
- #491: read the journal from the database with `DatabaseJournalSource` (PR #698, merged).

## In progress

- #492: PR #699 (`issue-492-journal-source-runtime`) open against `agents/journal-source`; ready for review and CI check.

## Next step

- Review and verify PR **#699** (issue **#492**) as `REVIEWER`.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/journal-source`.
- Issue PRs target `agents/journal-source`, not the default branch; the reviewer closes issues manually after merging.
- Run `tests/test_runtime_guard.py` when imports of `local_source.py`, `watchlist_refresh.py` or `journal_source.py` change.
