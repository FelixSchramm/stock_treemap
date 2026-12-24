---
next_role: WORKER
current_issue: 155
current_pr: null
integration_branch: agents/adhoc-analysis
issues: [153, 155, 156, 261, 264, 340, 341, 342]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #153 merged with PR #348 (merge commit `2b90ee6`): local ad-hoc request store, session-bound client and the `/api/adhoc/` endpoints, off by default. 3886 passed, 1 skipped; ruff passed.

## In progress

- (nothing)

## Next step

- Implement issue **#155** (opt-in CLI runner and output validation) as `WORKER`. The consumer side of #153 is `AdhocStore.pending`, `report` and `finish` in `backend/adhoc.py`; the only kind so far is `facts`, so #155 adds its own kind and consent field. Wire format: `docs/ADHOC_ANALYSIS.md`.

## Open questions / decisions taken

- None open for the owner. Settled choices of #153 are in `docs/decisions.md`.

## Known pitfalls

- Never force-push `agents/adhoc-analysis`.
- Issue PRs target `agents/adhoc-analysis`, not the default branch; the reviewer closes issues manually after merging.
- CI does not run for PRs against `agents/adhoc-analysis` (the workflow lists other branches), so the local test run is the only gate.
- The full suite takes about 9 minutes with `uv run --locked --with pytest-xdist pytest -n 3 --ignore=tests/test_request_client.py`; run `tests/test_request_client.py` as its own process, which may run at the same time.
