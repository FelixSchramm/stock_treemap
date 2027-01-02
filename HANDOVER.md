---
next_role: REVIEWER
current_issue: 505
current_pr: 715
integration_branch: agents/private-hosting
issues: [680, 677, 505, 506, 503, 504, 507, 501, 508, 509, 502]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#677** — PR **#714** merged as `67fb9d9`: product-neutral sign-in texts and the optional setting `APP_AUTH_EMPTY_AREA_TEXT`.
- Issue **#680** — PR **#713** merged as `1fc3c99`: at most three sessions per account, and a full pool refuses further sign-ins except the owner's.

## In progress

- Issue **#505** — PR **#715** (`issue-505-hosted-owner-entry`): owner-only hosted entry point `python -m portfolio_dashboard.web.hosted` ready for review.

## Next step

- Review and merge PR **#715** for issue **#505** as `REVIEWER` once GitHub CI (full suite and Chromium tests) is green.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/private-hosting`.
- Issue PRs target `agents/private-hosting`, not the default branch; the reviewer closes issues manually after merging.
