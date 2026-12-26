---
next_role: REVIEWER
current_issue: 397
current_pr: 423
integration_branch: agents/term-help
issues: [388, 397, 402, 398, 399, 400, 401, 403, 412]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #388: PR #422 merged into `agents/term-help` (`9f1bcb0`), issue closed. Full suite: 4675 passed, 1 skipped.

## In progress

- #397: PR #423 (branch `issue-397-term-field`, commit `4eb95bb`) is open against `agents/term-help`. Full suite: 4686 passed, 1 skipped.

## Next step

- Review PR **#423** for issue **#397** as `REVIEWER`; the PR body maps every acceptance criterion and has a reviewer brief.

## Open questions / decisions taken

- (none open)
- For the owner at rollout: `PORTFOLIO_WATCHLIST_RANGE` must include the column `ISIN`, and the Pi must have published snapshot schema 4 before the app with schema 5 is deployed (`docs/PI_BACKEND.md`).

## Known pitfalls

- Never force-push `agents/term-help`.
- Issue PRs target `agents/term-help`, not the default branch; the reviewer closes issues manually after merging.
- `gh issue view <n>` fails here (Projects classic deprecation); use `gh issue view <n> --json title,body,state,labels` (no comments).
