---
next_role: WORKER
current_issue: 398
current_pr: null
integration_branch: agents/term-help
issues: [388, 397, 402, 398, 399, 400, 401, 403, 412]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #402: PR #424 merged into `agents/term-help` (`6eda61a`), issue closed. Full suite: 4690 passed, 1 skipped.
- #397: PR #423 merged (`fda64f1`), issue closed.
- #388: PR #422 merged (`9f1bcb0`), issue closed.

## In progress

- (nothing in progress)

## Next step

- Implement #398 (term help for the tables of Rendite and for Risiko) as `WORKER`, on a branch off `agents/term-help`.

## Open questions / decisions taken

- (none open)
- Not verified: the term field on iOS Safari (needs the Popover API, iOS 17); the owner should try it once on the phone.
- For the owner at rollout: `PORTFOLIO_WATCHLIST_RANGE` must include the column `ISIN`, and the Pi must have published snapshot schema 4 before the app with schema 5 is deployed (`docs/PI_BACKEND.md`).

## Known pitfalls

- Never force-push `agents/term-help`.
- Issue PRs target `agents/term-help`, not the default branch; the reviewer closes issues manually after merging.
- `gh issue view <n>` fails here (Projects classic deprecation); use `gh issue view <n> --json title,body,state,labels` (no comments).
