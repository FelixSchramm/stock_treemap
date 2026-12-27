---
next_role: REVIEWER
current_issue: 427
current_pr: 439
integration_branch: agents/adhoc-live
issues: [427, 431, 409, 407, 416, 435, 436, 437, 438]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- **#427**: PR #439 is open and awaits review (full suite and ruff passed).

## Next step

- Review PR **#439** for issue **#427** as `REVIEWER`.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/adhoc-live`.
- `gh issue view <n>` fails on a Projects (classic) error without `--json` (e.g. `--json title,body,state,labels`).
- Issue PRs target `agents/adhoc-live`, not the default branch; the reviewer closes issues manually after merging.
