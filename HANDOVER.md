---
next_role: REVIEWER
current_issue: 597
current_pr: 625
integration_branch: agents/depot-tracking
issues: [595, 596, 597, 598]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#595**: reviewed and merged PR **#623** (`8dbc5c5`) into `agents/depot-tracking` after green GitHub CI (`52961669464` on `0396d31`); closed **#595**.
- Issue **#596**: reviewed and merged PR **#624** (`fb3591a`) into `agents/depot-tracking` after green GitHub CI (`52964530560` on `589ef39`); closed **#596**.

## In progress

- Issue **#597** implemented on `issue-597-performance-start-view` (`b70ff67`), PR **#625** open against `agents/depot-tracking`.

## Next step

- Review PR **#625** (issue **#597**) as `REVIEWER`, wait for green GitHub CI, merge into `agents/depot-tracking`, and close **#597**.

## Open questions / decisions taken

- Full test suite runs in GitHub CI only (host memory rule forbids running it locally on this machine).
- No Chromium/Playwright on this host, so AC6 (390 px light/dark wrap) was verified via CSS layout/tokens and existing rules rather than screenshots.
- Settled design choices for `#595` and `#596` are recorded in `docs/decisions.md` and `docs/specs/depot-tracking.md`.

## Known pitfalls

- Never force-push `agents/depot-tracking`.
- Issue PRs target `agents/depot-tracking`, not the default branch; the reviewer closes issues manually after merging.
