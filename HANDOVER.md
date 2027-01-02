---
next_role: REVIEWER
current_issue: 680
current_pr: 713
integration_branch: agents/private-hosting
issues: [680, 677, 505, 506, 503, 504, 507, 501, 508, 509, 502]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- Issue **#680** — PR **#713** (`issue-680-per-account-sessions`), awaiting review.

## Next step

- Review PR **#713** for issue **#680** as `REVIEWER` (wait for GitHub CI to turn green before merging).

## Open questions / decisions taken

- `#680`: `_MAX_SESSIONS_PER_ACCOUNT = 3`; full-pool 503 reuses `_UNAVAILABLE` (fixed German text, avoids pool-state oracle) and leaves the caller's existing bootstrap/session intact. Owner sign-ins evict the oldest non-owner session first; same-account session rotation replaces its handle in place.

## Known pitfalls

- Never force-push `agents/private-hosting`.
- Issue PRs target `agents/private-hosting`, not the default branch; the reviewer closes issues manually after merging.
