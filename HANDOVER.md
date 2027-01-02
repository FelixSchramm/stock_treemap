---
next_role: REVIEWER
current_issue: 503
current_pr: 717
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

- Issue **#503** — PR **#717** (`issue-503-hosted-readonly`): read-only hosted dashboard with hidden refresh/save/report controls, `#/import` & `#/berichte` redirecting to Start, DCF preview without saving, and `docs/WEB_APP.md` scope docs.

## Next step

- Review PR **#717** for issue **#503** as `REVIEWER`. Check CI (including the full test suite and Chromium 390/1280 px check in `tests/test_web_shell.py`), merge if clean, and close issue #503.

## Open questions / decisions taken

- `chromium` is not installed on this host, so visual verification at 390/1280 px runs in CI / reviewer environment.
- Behind `APP_AUTH_TLS_PROXY=1`, `app_auth._boundary` intercepts disallowed POSTs before `_WriteGuard`, returning its fixed German 403 (`Herkunfts- oder CSRF-Prüfung fehlgeschlagen.`).

## Known pitfalls

- Never force-push `agents/private-hosting`.
- Issue PRs target `agents/private-hosting`, not the default branch; the reviewer closes issues manually after merging.
