---
next_role: WORKER
current_issue: 350
current_pr: null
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

- Nothing.

## Next step

- Implement issue **#350** (ad-hoc analysis: `validate_output` in linear time, findings instead of exceptions) as `WORKER`, PR against `agents/cleanup`.

## Open questions / decisions taken

- None.

## Known pitfalls

- Never force-push `agents/cleanup`.
- Issue PRs target `agents/cleanup`, not the default branch; the reviewer closes issues manually after merging.
