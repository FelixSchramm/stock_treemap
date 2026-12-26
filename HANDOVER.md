---
next_role: REVIEWER
current_issue: 384
current_pr: 404
integration_branch: agents/cleanup
issues: [393, 384, 390, 350, 356, 123, 166, 167, 312, 315, 290, 291, 289]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#393**: PR #395 merged. Tests share the demo snapshot and skip disk syncs.

## In progress

- **#384**: PR #404 is open from `issue-384-faster-checks`, awaiting review.

## Next step

- Review PR **#404** for issue **#384** as `REVIEWER`.

## Open questions / decisions taken

- None.

## Known pitfalls

- Never force-push `agents/cleanup`.
- Issue PRs target `agents/cleanup`, not the default branch; the reviewer closes issues manually after merging.
