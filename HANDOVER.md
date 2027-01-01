---
next_role: REVIEWER
current_issue: 563
current_pr: 678
integration_branch: agents/app-auth
issues: [554, 555, 556, 557, 558, 559, 560, 561, 562, 563, 601]
---

# HANDOVER

## Done

- PR #676 merged as `bacd831` after full GitHub CI for `bb951ab`. Issue #562 is closed.
- `tests/test_web_isolation.py` shows the separation of two products and three accounts through the real app factory. No leak was found. The review extended the browser storage check to every tab.

## In progress

- PR #678 (issue #563) awaits review: `docs/APP_AUTH_SETUP.md`, skill corrections and `tests/test_app_auth_guide.py`. No runtime code changed.

## Next step

- Review PR #678. Locally run only `tests/test_app_auth_guide.py` and `tests/test_web_isolation.py`; the full suite runs in CI.
- Follow-up #677, outside this chain: login page texts that mention "Depot" for any product.

## Open questions

- The spec allows an app-auth owner session in private mode for #540. None is wired; the guide documents #540's own `REPORTS_OIDC_*` opt-in.
- Owner: Firebase's default "one account per email" setting can itself join a Google sign-in to an existing account with the same address. The app never links accounts. Which setting the real project uses is operator work, described in `docs/APP_AUTH_SETUP.md` (PR #678).
