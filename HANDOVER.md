---
next_role: REVIEWER
current_issue: 393
current_pr: 395
integration_branch: agents/cleanup
issues: [393, 384, 390, 350, 356, 123, 166, 167, 312, 315, 290, 291, 289]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- **#393**: PR #395 (branch `issue-393-faster-tests`) is open and waits for review.

## Next step

- Review PR #395 against issue **#393** as `REVIEWER`.

## Open questions / decisions taken

- None.

## Known pitfalls

- Never force-push `agents/cleanup`.
- Issue PRs target `agents/cleanup`, not the default branch; the reviewer closes issues manually after merging.
