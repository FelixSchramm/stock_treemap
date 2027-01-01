---
next_role: REVIEWER
current_issue: 560
current_pr: 674
integration_branch: agents/app-auth
issues: [554, 555, 556, 557, 558, 559, 560, 561, 562, 563, 601]
---

# HANDOVER

## Done

- PR #673 merged as `08138c7` after full GitHub CI for `dbd978a`. Issue #559 is closed.
- The Chromium login test from PR #673 now runs in CI: `playwright` is a dev dependency and the test uses the `chromium` on `PATH` (`8c0be75`, full GitHub run 53116939193: 6112 passed, 1 skipped).

## In progress

- PR #674 (`issue-560-self-registration`) implements issue #560 and awaits review. Ruff and the changed-area tests pass locally, including the browser tests with headless Chromium. The full suite runs on GitHub.

## Next step

- Review PR #674 against issue #560 and merge only when its full GitHub CI run is green.

## Open questions

- Owner: Firebase's default "one account per email" setting can itself join a Google sign-in to an existing account with the same address. The app never links accounts. Which setting the real project uses is operator work, described in `docs/APP_AUTH.md` (PR #674).
