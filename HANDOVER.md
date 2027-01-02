---
next_role: WORKER
current_issue: 677
current_pr: null
integration_branch: agents/private-hosting
issues: [680, 677, 505, 506, 503, 504, 507, 501, 508, 509, 502]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#680** — PR **#713** merged as `1fc3c99`: at most three sessions per account, and a full pool refuses further sign-ins except the owner's.

## In progress

- (nothing)

## Next step

- Implement issue **#677** (login page texts of a second product without "Depot") as `WORKER`.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/private-hosting`.
- Issue PRs target `agents/private-hosting`, not the default branch; the reviewer closes issues manually after merging.
