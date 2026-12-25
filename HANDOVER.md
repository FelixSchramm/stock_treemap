---
next_role: WORKER
current_issue: 363
current_pr: null
integration_branch: agents/depot-performance
issues: [358, 359, 360, 361, 362, 363, 364, 365, 366, 367]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#358** (ADR 0017, disposal and lot records, performance core): PR #378 merged as `f5030f9`, issue closed (4303 passed, 1 skipped; ruff clean).
- **#359** (time-weighted return, taxes, dividends, yearly figures, sales summary): PR #379 merged as `1a9ee5b`, issue closed (4332 passed, 1 skipped; ruff clean).
- **#360** (price and dividend histories for every traded instrument and five comparison ETFs): PR #380 merged as `9f6d15a`, issue closed (4369 passed, 1 skipped; ruff clean).
- **#361** (nightly step `depot-performance`, snapshot result, demo data): PR #381 merged as `263f002`, issue closed (4379 passed, 1 skipped; ruff clean).
- **#362** (web app: Depot sub-area Rendite): PR #382 merged as `2e18077`, issue closed (4394 passed, 1 skipped; ruff clean).

## In progress

- Nothing. #363 has not been started.

## Next step

- Implement #363 (pure risk core: concentration, leverage exposure, stress cases, volatility, holding periods) as `WORKER`, on a branch off `agents/depot-performance`.

## Open questions / decisions taken

- A verified listing Yahoo no longer serves stays "n. v." and keeps each run partial until the owner clears `geprueft` (then it is estimated). Assumption for the owner to confirm, documented in ADR 0017 and `docs/PI_BACKEND.md`.
- #362: the gain chart also draws the Nettokäufe line, the literal reading of "the euro charts". Assumption for the owner to confirm; it flattens the gain curves when much more is invested than gained, and a dashed zero line would be the alternative.

## Known pitfalls

- Never force-push `agents/depot-performance`.
- The full suite takes about 12 to 14 minutes on the Pi: run it in the background.
- CI does not run for PRs against `agents/depot-performance`; the local full suite is the only check.
- Issue PRs target `agents/depot-performance`, not the default branch; the reviewer closes issues manually after merging.
