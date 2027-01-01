---
next_role: WORKER
current_issue: 601
current_pr: null
integration_branch: agents/app-auth
issues: [554, 555, 556, 557, 558, 559, 560, 561, 562, 563, 601]
---

# HANDOVER

## Done

- PR #678 merged as `fe1325b` after full GitHub CI for `78fbf1f`. Issue #563 is closed.
- `docs/APP_AUTH_SETUP.md` is the operator guide for setup and rollback. `tests/test_app_auth_guide.py` runs its host entry point, backup command and disable steps. The review needed no fixes.

## In progress

- Nothing.

## Next step

- Start issue #601 (only the owner approves new registrations). Today every verified account is a member at once; the mapping (`identity/store.py`, schema v1) stores neither a state nor a name, mail address or date.
- Update `docs/APP_AUTH_SETUP.md` and `docs/APP_AUTH.md` with the new states, the owner view and the schema change.
- Locally run only the affected test files, one pytest process at a time; the full suite runs in CI.
- Follow-up #677, outside this chain: login page texts that mention "Depot" for any product.

## Open questions

- The spec allows an app-auth owner session in private mode for #540. None is wired; the guide documents #540's own `REPORTS_OIDC_*` opt-in.
- Owner: Firebase's default "one account per email" setting can itself join a Google sign-in to an existing account with the same address. The app never links accounts. Which setting the real project uses is operator work, described in `docs/APP_AUTH_SETUP.md`.
