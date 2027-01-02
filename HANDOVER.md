---
next_role: REVIEWER
current_issue: 506
current_pr: 716
integration_branch: agents/private-hosting
issues: [680, 677, 505, 506, 503, 504, 507, 501, 508, 509, 502]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#505** — PR **#715** merged as `e6fd2e3`: owner-only hosted start with `python -m portfolio_dashboard.web.hosted`, reading a snapshot directory or R2.
- Issue **#677** — PR **#714** merged as `67fb9d9`: product-neutral sign-in texts and the optional setting `APP_AUTH_EMPTY_AREA_TEXT`.
- Issue **#680** — PR **#713** merged as `1fc3c99`: at most three sessions per account, and a full pool refuses further sign-ins except the owner's.

## In progress

- Issue **#506** — PR **#716** open (`issue-506-tls-proxy-guards` -> `agents/private-hosting`): opt-in `APP_AUTH_TLS_PROXY=1` for `python -m portfolio_dashboard.web.hosted` (strict `X-Forwarded-Proto: https`, allowlisted writes, sign-in rate limit, signed stateless bootstraps, `access_log=False`, tested route table in `docs/APP_AUTH.md`).

## Next step

- Review PR **#716** for issue **#506** as `REVIEWER`, wait for the full GitHub CI suite on the PR head commit, and close issue **#506** manually after merging.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/private-hosting`.
- Issue PRs target `agents/private-hosting`, not the default branch; the reviewer closes issues manually after merging.
