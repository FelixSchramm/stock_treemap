---
next_role: WORKER
current_issue: 359
current_pr: null
integration_branch: agents/depot-performance
issues: [358, 359, 360, 361, 362, 363, 364, 365, 366, 367]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#358** (ADR 0017, disposal and lot records, performance core): PR #378 merged as `f5030f9`, issue closed (4303 passed, 1 skipped; ruff clean).

## In progress

- (nothing)

## Next step

- Implement **#359** as `WORKER`: extend `src/portfolio_dashboard/performance.py` with time-weighted return, taxes, estimated dividends, yearly figures and the sales summary.

## Open questions / decisions taken

- (none)

## Known pitfalls

- Never force-push `agents/depot-performance`.
- The full suite takes about 11 minutes on the Pi: run it in the background.
- CI does not run for PRs against `agents/depot-performance`; the local full suite is the only check.
- Issue PRs target `agents/depot-performance`, not the default branch; the reviewer closes issues manually after merging.
