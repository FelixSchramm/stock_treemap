---
next_role: WORKER
current_issue: 504
current_pr: null
integration_branch: agents/private-hosting
issues: [680, 677, 505, 506, 503, 504, 507, 501, 508, 509, 502]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#503** — PR **#717** merged as `efcc552`: read-only hosted dashboard without refresh, save, ad-hoc and report controls, with a DCF preview and one fixed German text.
- Issue **#506** — PR **#716** merged as `e856f5c`: opt-in `APP_AUTH_TLS_PROXY=1` for the hosted start, sign-in limits, stateless signed bootstraps and a tested route table.
- Issue **#505** — PR **#715** merged as `e6fd2e3`: owner-only hosted start with `python -m portfolio_dashboard.web.hosted`, reading a snapshot directory or R2.
- Issue **#677** — PR **#714** merged as `67fb9d9`: product-neutral sign-in texts and the optional setting `APP_AUTH_EMPTY_AREA_TEXT`.
- Issue **#680** — PR **#713** merged as `1fc3c99`: at most three sessions per account, and a full pool refuses further sign-ins except the owner's.

## In progress

- Nothing. Issue **#504** has not been started.

## Next step

- `WORKER`: implement issue **#504** (keep the hosted dashboard usable when storage is unavailable) on a branch from `agents/private-hosting`.

## Open questions / decisions taken

- None open.

## Known pitfalls

- Never force-push `agents/private-hosting`.
- Issue PRs target `agents/private-hosting`, not the default branch; the reviewer closes issues manually after merging.
