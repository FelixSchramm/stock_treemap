---
next_role: WORKER
current_issue: 384
current_pr: null
integration_branch: agents/cleanup
issues: [393, 384, 390, 350, 356, 123, 166, 167, 312, 315, 290, 291, 289]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#393**: PR #395 merged. Tests share the demo snapshot and skip disk syncs.

## In progress

- Nothing.

## Next step

- Implement issue **#384** as `WORKER` on a new branch from `agents/cleanup`.

## Open questions / decisions taken

- None.

## Known pitfalls

- Never force-push `agents/cleanup`.
- Issue PRs target `agents/cleanup`, not the default branch; the reviewer closes issues manually after merging.
