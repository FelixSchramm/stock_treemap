---
next_role: WORKER
current_issue: 503
current_pr: null
integration_branch: agents/private-hosting
issues: [680, 677, 505, 506, 503, 504, 507, 501, 508, 509, 502]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#506** — PR **#716** merged as `e856f5c`: opt-in `APP_AUTH_TLS_PROXY=1` for the hosted start, sign-in limits, stateless signed bootstraps and a tested route table.
- Issue **#505** — PR **#715** merged as `e6fd2e3`: owner-only hosted start with `python -m portfolio_dashboard.web.hosted`, reading a snapshot directory or R2.
- Issue **#677** — PR **#714** merged as `67fb9d9`: product-neutral sign-in texts and the optional setting `APP_AUTH_EMPTY_AREA_TEXT`.
- Issue **#680** — PR **#713** merged as `1fc3c99`: at most three sessions per account, and a full pool refuses further sign-ins except the owner's.

## In progress

- (none)

## Next step

- Implement issue **#503** (serve a read-only dashboard in hosted mode) as `WORKER`, on a branch off `agents/private-hosting`. A new or removed route also needs its row in the route table of `docs/APP_AUTH.md`.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/private-hosting`.
- Issue PRs target `agents/private-hosting`, not the default branch; the reviewer closes issues manually after merging.
