---
next_role: REVIEWER
current_issue: 343
current_pr: 370
integration_branch: agents/market-sentiment
issues: [343, 344, 345, 346, 347]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- **#343**: PR #370 open (branch `issue-343-market-sentiment-model`), waiting for review.

## Next step

- Review PR #370 for issue **#343** as `REVIEWER`.

## Open questions / decisions taken

- The full test suite takes about 18 minutes on the Pi; run it in the background with a long timeout.
- ADR 0016 is "Vorgeschlagen" until the owner accepts it.

## Known pitfalls

- Never force-push `agents/market-sentiment`.
- Issue PRs target `agents/market-sentiment`, not the default branch; the reviewer closes issues manually after merging.
