---
next_role: REVIEWER
current_issue: 601
current_pr: 679
integration_branch: agents/app-auth
issues: [554, 555, 556, 557, 558, 559, 560, 561, 562, 563, 601]
---

# HANDOVER

## Done

- PR #678 merged as `fe1325b` after full GitHub CI for `78fbf1f`. Issue #563 is closed.
- `docs/APP_AUTH_SETUP.md` is the operator guide for setup and rollback. `tests/test_app_auth_guide.py` runs its host entry point, backup command and disable steps. The review needed no fixes.

## In progress

- PR #679 (issue #601) awaits review: new accounts wait for the owner's approval; owner page `/accounts`.

## Next step

- Review PR #679. Locally run only the affected test files, one pytest process at a time; the full suite runs in CI and was not run on this host.
- Browser tests skip here unless a `chromium` wrapper for the Playwright headless shell is on `PATH`.
- Follow-up #677, outside this chain: login page texts that mention "Depot" for any product.

## Open questions

- The spec allows an app-auth owner session in private mode for #540. None is wired; the guide documents #540's own `REPORTS_OIDC_*` opt-in.
- Owner: Firebase's default "one account per email" setting can itself join a Google sign-in to an existing account with the same address. The app never links accounts. Which setting the real project uses is operator work, described in `docs/APP_AUTH_SETUP.md`.
- Owner: email/password accounts carry no provider name, so the owner view shows "Ohne Namen" next to the mail address. A name field at registration would need its own issue.
