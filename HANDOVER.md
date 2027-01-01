---
next_role: WORKER
current_issue: 484
current_pr: null
integration_branch: agents/d1-journal
issues: [483, 484, 485, 486, 682, 487, 488, 489]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#483**: journal database with versioned migrations, merged with PR #683.

## In progress

- Nothing.

## Next step

- Implement #484 as `WORKER`: the first business tables, as migration `0002`.

## Open questions / decisions taken

- None open.

## Known pitfalls

- Never force-push `agents/d1-journal`.
- Issue PRs target `agents/d1-journal`, not the default branch; the reviewer closes issues manually after merging.
