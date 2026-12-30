---
next_role: REVIEWER
current_issue: 461
current_pr: 574
integration_branch: agents/fundamentals-coverage
issues: [459, 460, 461, 462, 463, 464]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#459** merged via PR **#572** (`e644c80`): weekly analysis datasets now catch up midweek when missing, failed with a passing reason, or at least seven Berlin calendar days old. Issue #459 closed.
- Issue **#460** merged via PR **#573** (`98a3ca8`): `refresh_analysis_data` now orders selected companies with Depot (`depot` in `sources`) first, then never-attempted and oldest `info` attempts, then key (`--limit` still selects by key first). Issue #460 closed.

## In progress

- Issue **#461** implemented on `issue-461-valuation-catch-up` (PR **#574**): mapped shares without blocking identity issues or a `ScenarioConflict` are now also due when neither the stored entry nor a saved scenario document supplies a report set matching the current owner inputs.

## Next step

- Review and merge PR **#574** for issue **#461** as `REVIEWER`.

## Open questions / decisions taken

- No open questions.

## Known pitfalls

- Never force-push `agents/fundamentals-coverage`.
- Issue PRs target `agents/fundamentals-coverage`, not the default branch; the reviewer closes issues manually after merging.
