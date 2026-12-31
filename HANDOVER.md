---
next_role: WORKER
current_issue: 596
current_pr: null
integration_branch: agents/depot-tracking
issues: [595, 596, 597, 598]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#595**: reviewed and merged PR **#623** (`8dbc5c5`) into `agents/depot-tracking` after green GitHub CI (`52961669464` on `0396d31`); closed **#595**.

## In progress

- None.

## Next step

- Implement issue **#596** as `WORKER` on a new branch off `agents/depot-tracking`.

## Open questions / decisions taken

- Full test suite runs in GitHub CI only (host memory rule forbids running it locally on this machine).
- Settled design choice for `#595` recorded in `docs/decisions.md` and `docs/adr/0017-rendite-und-risiko.md`.

## Known pitfalls

- Never force-push `agents/depot-tracking`.
- Issue PRs target `agents/depot-tracking`, not the default branch; the reviewer closes issues manually after merging.
