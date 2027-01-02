---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/journal-source
issues: [490, 491, 492, 493, 494, 693, 694, 495, 695, 696]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #490 to #494 and #693: common journal source, database reads, substitute prices and database bookings (PRs #697 to #700, #702, #704, merged).
- #694: corrections, undo, watchlist changes and manual prices go to the selected journal; the active marker stops all Sheet writers (PR #705, merged).
- #495: nightly Sheet-vs-database comparison after the published daily run, clean-day counter and alert, off by default (PR #706, merged).
- #695: read-only copy of the active journal in three own Sheet tabs after each booking and nightly, off by default (PR #708, merged).
- #696: `switch-check`, `activate`, `changes-since-switch` and `deactivate`, migration `0009`, switch guide in `docs/JOURNAL_DB.md` (PR #709, merged).

## In progress

- Nothing. All issues of epic #478 in this run are merged into `agents/journal-source`.

## Next step

- Owner: review and merge `agents/journal-source` into `main`. The switch itself follows the guide in `docs/JOURNAL_DB.md` (`## Umstellung`) and needs 28 clean days first.

## Open questions / decisions taken

- #703 (owner decision, not blocking): stored closes stop serving as substitutes after 14 days.
- #707 (owner decision, not blocking): rows other than bookings that were removed from the Sheet stay a difference every night, and one failed formula in `Kurse_manuell` or `Derivate` resets the clean-day counter.
- #710 (owner decision, not blocking): watchlist entries without an ISIN stay a difference after the way back to the Sheet.

## Known pitfalls

- Never force-push `agents/journal-source`.
- Issue PRs target `agents/journal-source`, not the default branch; the reviewer closes issues manually after merging.
- Run `tests/test_runtime_guard.py` when imports of `local_source.py`, `watchlist_refresh.py` or `journal_source.py` change.
- Run `tests/test_run_status.py` when `run_steps` in `backend/daily.py` changes; its settings have no source, so read the source only inside the step that needs it.
- With `JOURNAL_DB_FILE` set, the Sheet writers refuse until that file has the current schema. A new migration therefore needs the upgrade before the next Sheet booking.
