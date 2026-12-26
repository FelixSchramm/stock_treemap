---
next_role: REVIEWER
current_issue: 390
current_pr: 405
integration_branch: agents/cleanup
issues: [393, 384, 390, 350, 356, 123, 166, 167, 312, 315, 290, 291, 289]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#393**: PR #395 merged. Tests share the demo snapshot and skip disk syncs.
- **#384**: PR #404 merged as `6a49384`, no review fixes. Node scripts may take 180 s, the ad-hoc command test no longer sleeps, fewer theme variants are drawn. For `2b3a75b`: 4542 passed, 1 skipped, ruff clean.

## In progress

- **#390**: PR #405 open. Documentation only; 4542 passed, 1 skipped, ruff clean. The quoted `SEC_USER_AGENT` example is a comment in the env template, so the placeholder test stays unchanged.

## Next step

- Review PR #405 for issue **#390** as `REVIEWER`.

## Open questions / decisions taken

- None.

## Known pitfalls

- Never force-push `agents/cleanup`.
- Issue PRs target `agents/cleanup`, not the default branch; the reviewer closes issues manually after merging.
