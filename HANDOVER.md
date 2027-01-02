---
next_role: REVIEWER
current_issue: 677
current_pr: 714
integration_branch: agents/private-hosting
issues: [680, 677, 505, 506, 503, 504, 507, 501, 508, 509, 502]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#680** — PR **#713** merged as `1fc3c99`: at most three sessions per account, and a full pool refuses further sign-ins except the owner's.

## In progress

- Issue **#677** — PR **#714** (`issue-677-neutral-login-texts`, commit `06f4d4b`): product-neutral login defaults and configurable `APP_AUTH_EMPTY_AREA_TEXT`.

## Next step

- Review PR **#714** for issue **#677** as `REVIEWER`. Check that the full GitHub CI suite (including Chromium tests skipped locally) is green before merging.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/private-hosting`.
- Issue PRs target `agents/private-hosting`, not the default branch; the reviewer closes issues manually after merging.
