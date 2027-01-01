---
next_role: WORKER
current_issue: 563
current_pr: null
integration_branch: agents/app-auth
issues: [554, 555, 556, 557, 558, 559, 560, 561, 562, 563, 601]
---

# HANDOVER

## Done

- PR #676 merged as `bacd831` after full GitHub CI for `bb951ab`. Issue #562 is closed.
- `tests/test_web_isolation.py` shows the separation of two products and three accounts through the real app factory. No leak was found. The review extended the browser storage check to every tab.

## In progress

- Nothing. Issue #563 has not been started.

## Next step

- Start issue #563 (rehearse the skill, document setup and rollback). The two products in `tests/test_web_isolation.py` are the second-product fixture for its AC1. Evidence, gaps and remaining coupling are in `docs/APP_AUTH.md`.
- Follow-up #677, outside this chain: login page texts that mention "Depot" for any product.

## Open questions

- Owner: Firebase's default "one account per email" setting can itself join a Google sign-in to an existing account with the same address. The app never links accounts. Which setting the real project uses is operator work, described in `docs/APP_AUTH.md`.
