---
next_role: WORKER
current_issue: 343
current_pr: null
integration_branch: agents/market-sentiment
issues: [343, 344, 345, 346, 347]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- (nothing)

## Next step

- Start with issue **#343** as `WORKER`.

## Open questions / decisions taken

- <Record any environment constraints or conservative assumptions taken during autonomous sessions.>

## Known pitfalls

- Never force-push `agents/market-sentiment`.
- Issue PRs target `agents/market-sentiment`, not the default branch; the reviewer closes issues manually after merging.
