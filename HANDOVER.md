---
next_role: WORKER
current_issue: 562
current_pr: null
integration_branch: agents/app-auth
issues: [554, 555, 556, 557, 558, 559, 560, 561, 562, 563, 601]
---

# HANDOVER

## Done

- PR #675 merged as `915550d` after full GitHub CI for `7ea49dd`. Issue #561 is closed.
- Members have an empty personal area. The owner dashboard has sign-out and rechecks the session after a tab change or a refusal. The review made a refusal cover the page at once and kept the keyboard focus over a recheck.

## In progress

- Nothing.

## Next step

- Implement issue #562: prove account and product isolation across the web stack.

## Open questions

- Owner: Firebase's default "one account per email" setting can itself join a Google sign-in to an existing account with the same address. The app never links accounts. Which setting the real project uses is operator work, described in `docs/APP_AUTH.md`.
