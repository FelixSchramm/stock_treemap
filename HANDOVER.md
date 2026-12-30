---
next_role: REVIEWER
current_issue: 467
current_pr: 581
integration_branch: agents/depot-reliability
issues: [466, 467, 468, 469, 470, 471, 472, 473, 474, 475]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#466**: PR **#579** merged into `agents/depot-reliability` (`2348382`; review fix `f2e2d53`); follow-up **#580** opened for `markets.py` fallback timestamp retention.

## In progress

- Issue **#467**: PR **#581** (`issue-467-freshness-status` -> `agents/depot-reliability`, commit `08dd9c1`).

## Next step

- Review PR **#581** for issue **#467** as `REVIEWER`.

## Open questions / decisions taken

- (none — settled decisions recorded in `docs/decisions.md`)

## Known pitfalls

- Never force-push `agents/depot-reliability`.
- Issue PRs target `agents/depot-reliability`, not the default branch; the reviewer closes issues manually after merging.
