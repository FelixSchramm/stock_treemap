---
next_role: REVIEWER
current_issue: 414
current_pr: 649
integration_branch: agents/follow-ups
issues: [414, 447, 449, 580, 606, 608, 622]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- Issue **#414** — PR **#649** (`issue-414-timezone-check` → `agents/follow-ups`), ready for review.

## Next step

- Review PR **#649** for issue **#414** as `REVIEWER`.

## Open questions / decisions taken

- Signal-card mismatch note reuses `CardField.detail` (no `SignalCardData` schema change; note repeats per populated close-based field across Streamlit, Web App and MCP). Watchlist-only live runs with `exchange_timezone_mismatch` were left out of scope (#414 targets Depot).

## Known pitfalls

- Never force-push `agents/follow-ups`.
- Issue PRs target `agents/follow-ups`, not the default branch; the reviewer closes issues manually after merging.
