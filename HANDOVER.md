---
next_role: REVIEWER
current_issue: 561
current_pr: 675
integration_branch: agents/app-auth
issues: [554, 555, 556, 557, 558, 559, 560, 561, 562, 563, 601]
---

# HANDOVER

## Done

- PR #674 merged as `a017a91` after full GitHub CI for `65e4298`. Issue #560 is closed.
- The public page now has registration, verification, resend and recovery views. The review fixed the missing reason for a used-up resend and one focus assertion that could not fail.

## In progress

- PR #675 implements issue #561 (personal area, sign-out, session rechecks) and awaits review.

## Next step

- Review PR #675. Its reviewer brief lists the judgment calls and limits.

## Open questions

- Owner: Firebase's default "one account per email" setting can itself join a Google sign-in to an existing account with the same address. The app never links accounts. Which setting the real project uses is operator work, described in `docs/APP_AUTH.md`.
