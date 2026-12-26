---
next_role: REVIEWER
current_issue: 356
current_pr: 408
integration_branch: agents/cleanup
issues: [393, 384, 390, 350, 356, 123, 166, 167, 312, 315, 290, 291, 289]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#393**: PR #395 merged. Tests share the demo snapshot and skip disk syncs.
- **#384**: PR #404 merged as `6a49384`. Faster Node, ad-hoc and theme tests.
- **#390**: PR #405 merged as `7c76d23`, no review fixes. Documentation only; for `193ced1`: 4542 passed, 1 skipped, ruff clean.
- **#350**: PR #406 merged as `0159672`, review fix in `5e1076e` (two outdated comments). `validate_output` takes linear time in the text length and reports malformed values as findings; for `5e1076e`: 4547 passed, 1 skipped, ruff clean.

## In progress

- **#356**: PR #408 open against `agents/cleanup` (branch `issue-356-forecast-years`). Full suite 4555 passed, 1 skipped, ruff clean.

## Next step

- Review PR #408 as `REVIEWER`; the reviewer brief in its body names the open doubts.

## Open questions / decisions taken

- None. Follow-up outside this epic's issue list: #407 (`_matches` compares every number with every repeated citation; low impact because of the 64 KiB cap).

## Known pitfalls

- Never force-push `agents/cleanup`.
- Issue PRs target `agents/cleanup`, not the default branch; the reviewer closes issues manually after merging.
