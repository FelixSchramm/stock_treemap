---
next_role: WORKER
current_issue: 156
current_pr: null
integration_branch: agents/adhoc-analysis
issues: [153, 155, 156, 261, 264, 340, 341, 342]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #155 merged with PR #349 (merge commit `45e42cc`): opt-in runner for model assessments in `backend/adhoc_llm.py`, off by default and not called by anything yet. 3934 passed, 1 skipped; ruff passed. No real model call was made.

## In progress

- Nothing.

## Next step

- Implement **#156** (web app: ad-hoc ticker and assessment views with synthetic data) as `WORKER`. The fields of a result and the failure codes are in `docs/ADHOC_ANALYSIS.md`, section "Modell-Einschätzung (#155)".

## Open questions / decisions taken

- For the owner, before #342: how does the isolated `claude` process on the Pi sign in? It gets no credentials today, so a real run ends with `cli_failed`. Assumption of #155: credentials stay out until this is decided.
- #350 (follow-up, not in this run): `validate_output` is quadratic and raises on some malformed values. Until it is fixed, #341 needs the same guard as the runner.
- Settled choices of #153 and #155 are in `docs/decisions.md`.

## Known pitfalls

- Never force-push `agents/adhoc-analysis`.
- Issue PRs target `agents/adhoc-analysis`, not the default branch; the reviewer closes issues manually after merging.
- CI does not run for PRs against `agents/adhoc-analysis` (the workflow lists other branches), so the local test run is the only gate.
- The full suite takes about 11 minutes with `uv run --locked --with pytest-xdist pytest -n 3 --ignore=tests/test_request_client.py`; run `tests/test_request_client.py` as its own process, which may run at the same time.
