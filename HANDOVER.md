---
next_role: REVIEWER
current_issue: 358
current_pr: 378
integration_branch: agents/depot-performance
issues: [358, 359, 360, 361, 362, 363, 364, 365, 366, 367]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- **#358** implemented on `issue-358-performance-core`, PR #378 waits for review (4296 passed, 1 skipped; ruff clean).

## Next step

- Review PR #378 as `REVIEWER`.

## Open questions / decisions taken

- #358, assumption: a transfer-in without reference counts as a net purchase with its `betrag_eur`; the epic spec names only Kauf, Sparplan and Verkauf (recorded in ADR 0017, owner may revise).

## Known pitfalls

- Never force-push `agents/depot-performance`.
- The full suite takes about 11 minutes on the Pi: run it in the background.
- Issue PRs target `agents/depot-performance`, not the default branch; the reviewer closes issues manually after merging.
