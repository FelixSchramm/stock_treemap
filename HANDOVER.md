---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/app-auth
issues: [554, 555, 556, 557, 558, 559, 560, 561, 562, 563, 601]
---

# HANDOVER

## Done

- PR #679 merged as `648a662` after full GitHub CI for `9239a9e` (6231 passed, 1 skipped). Issue #601 is closed: new accounts wait for the owner's approval on `/accounts`.
- The review fixed a label that broke within the word at 390 px and kept the account names covered when a decision ends in a hidden tab.
- All issues of this chain are closed.

## In progress

- Nothing.

## Next step

- None in this chain. Merging `agents/app-auth` into `main` is the owner's decision.
- Follow-ups outside this chain: #677 (login page texts that mention "Depot" for any product) and #680 (one account's sign-ins can evict other sessions; fix before public sign-ins).

## Open questions

- The spec allows an app-auth owner session in private mode for #540. None is wired; the guide documents #540's own `REPORTS_OIDC_*` opt-in.
- Owner: Firebase's default "one account per email" setting can itself join a Google sign-in to an existing account with the same address. The app never links accounts. Which setting the real project uses is operator work, described in `docs/APP_AUTH_SETUP.md`.
- Owner: email/password accounts carry no provider name, so the owner view shows "Ohne Namen" next to the mail address. A name field at registration would need its own issue.
