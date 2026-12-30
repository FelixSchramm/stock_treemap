---
next_role: REVIEWER
current_issue: 455
current_pr: 457
integration_branch: agents/depot-usd
issues: [455, 456]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- PR **#457** for issue **#455** on branch `issue-455-missing-usd-rate` (keep EUR Sheet value when FX rate to EUR is missing).

## Next step

- Review PR **#457** for issue **#455** as `REVIEWER`.

## Open questions / decisions taken

- <Record any environment constraints or conservative assumptions taken during autonomous sessions.>

## Known pitfalls

- Never force-push `agents/depot-usd`.
- Issue PRs target `agents/depot-usd`, not the default branch; the reviewer closes issues manually after merging.
