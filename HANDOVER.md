---
next_role: REVIEWER
current_issue: 360
current_pr: 380
integration_branch: agents/depot-performance
issues: [358, 359, 360, 361, 362, 363, 364, 365, 366, 367]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#358** (ADR 0017, disposal and lot records, performance core): PR #378 merged as `f5030f9`, issue closed (4303 passed, 1 skipped; ruff clean).
- **#359** (time-weighted return, taxes, dividends, yearly figures, sales summary): PR #379 merged as `1a9ee5b`, issue closed (4332 passed, 1 skipped; ruff clean).

## In progress

- **#360** (price and dividend histories for every traded instrument and five comparison ETFs): PR #380 from `issue-360-performance-prices`, ready for review (4363 passed, 1 skipped; ruff clean).

## Next step

- Review **PR #380** as `REVIEWER` against the acceptance criteria of #360; the PR body has the evidence and a reviewer brief.
- For the spec's `## Learnings` (needed by #361): `PerformancePrices.problem` must make the whole performance "n. v."; `load_performance_prices` reads without requests; `coordinator.journal` holds tables and ledger of the depot read.

## Open questions / decisions taken

- A verified listing Yahoo no longer serves stays "n. v." and keeps each run partial until the owner clears `geprueft` (then it is estimated). Assumption of the worker, documented in ADR 0017 and `docs/PI_BACKEND.md`.

## Known pitfalls

- Never force-push `agents/depot-performance`.
- The full suite takes about 12 to 14 minutes on the Pi: run it in the background.
- CI does not run for PRs against `agents/depot-performance`; the local full suite is the only check.
- Issue PRs target `agents/depot-performance`, not the default branch; the reviewer closes issues manually after merging.
