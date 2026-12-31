---
next_role: REVIEWER
current_issue: 596
current_pr: 624
integration_branch: agents/depot-tracking
issues: [595, 596, 597, 598]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#595**: reviewed and merged PR **#623** (`8dbc5c5`) into `agents/depot-tracking` after green GitHub CI (`52961669464` on `0396d31`); closed **#595**.

## In progress

- Issue **#596**: PR **#624** (`issue-596-performance-start-setting`, head `589ef39`) opened against `agents/depot-tracking` and ready for review.

## Next step

- Review PR **#624** for issue **#596** as `REVIEWER`, wait for green GitHub CI on `589ef39`, merge into `agents/depot-tracking`, and close **#596**.

## Open questions / decisions taken

- Full test suite runs in GitHub CI only (host memory rule forbids running it locally on this machine).
- Settled design choice for `#595` recorded in `docs/decisions.md` and `docs/adr/0017-rendite-und-risiko.md`.
- Settled design choice for `#596` recorded in `docs/decisions.md` (`demo_snapshot/manifest.json` stays without `source_times` per `#466`).

## Known pitfalls

- Never force-push `agents/depot-tracking`.
- Issue PRs target `agents/depot-tracking`, not the default branch; the reviewer closes issues manually after merging.
