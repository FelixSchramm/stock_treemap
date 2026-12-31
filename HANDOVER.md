---
next_role: REVIEWER
current_issue: 598
current_pr: 626
integration_branch: agents/depot-tracking
issues: [595, 596, 597, 598]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#595**: reviewed and merged PR **#623** (`8dbc5c5`) into `agents/depot-tracking` after green GitHub CI (`52961669464` on `0396d31`); closed **#595**.
- Issue **#596**: reviewed and merged PR **#624** (`fb3591a`) into `agents/depot-tracking` after green GitHub CI (`52964530560` on `589ef39`); closed **#596**.
- Issue **#597**: reviewed (including visual checks at 390 px and 1280 px in light/dark) and merged PR **#625** (`87e1744`) into `agents/depot-tracking` after green GitHub CI (`52967422172` on `b70ff67`); closed **#597**.

## In progress

- Issue **#598** implemented on `issue-598-watchlist-checked-type` (`6befdbd`); PR **#626** opened against `agents/depot-tracking`.

## Next step

- Review PR **#626** for issue **#598** as `REVIEWER`, wait for green GitHub CI (full suite runs there per host memory rule), merge into `agents/depot-tracking`, and close **#598**.

## Open questions / decisions taken

- Full test suite runs in GitHub CI only (host memory rule forbids running it locally on this machine).
- Settled design choices for `#595`, `#596`, and `#597` are recorded in `docs/decisions.md` and `docs/specs/depot-tracking.md`.

## Known pitfalls

- Never force-push `agents/depot-tracking`.
- Issue PRs target `agents/depot-tracking`, not the default branch; the reviewer closes issues manually after merging.
