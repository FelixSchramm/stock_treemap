---
next_role: REVIEWER
current_issue: 460
current_pr: 573
integration_branch: agents/fundamentals-coverage
issues: [459, 460, 461, 462, 463, 464]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#459** merged via PR **#572** (`e644c80`): weekly analysis datasets now catch up midweek when missing, failed with a passing reason, or at least seven Berlin calendar days old. Issue #459 closed.

## In progress

- Issue **#460** implemented on `issue-460-fetch-order` (PR **#573**, commit `23bbb71`): orders `refresh_analysis_data` by Depot first, then never-attempted and oldest `info` attempt, then key (`--limit` still selects by key first).

## Next step

- Review PR **#573** for issue **#460** as `REVIEWER`.

## Open questions / decisions taken

- No open questions.

## Known pitfalls

- Never force-push `agents/fundamentals-coverage`.
- Issue PRs target `agents/fundamentals-coverage`, not the default branch; the reviewer closes issues manually after merging.
