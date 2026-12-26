---
next_role: REVIEWER
current_issue: 350
current_pr: 406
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

## In progress

- **#350**: PR #406 open (`issue-350-linear-validate-output`); 4547 passed, 1 skipped, ruff clean.

## Next step

- Review PR #406 for issue **#350** as `REVIEWER`.

## Open questions / decisions taken

- #350: `_matches` still costs numbers x cited values (repeated fact ids: 18 s in a synthetic case); left out as outside the `_tokens` scope, see PR #406.

## Known pitfalls

- Never force-push `agents/cleanup`.
- Issue PRs target `agents/cleanup`, not the default branch; the reviewer closes issues manually after merging.
