---
next_role: REVIEWER
current_issue: 155
current_pr: 349
integration_branch: agents/adhoc-analysis
issues: [153, 155, 156, 261, 264, 340, 341, 342]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #153 merged with PR #348 (merge commit `2b90ee6`): local ad-hoc request store, session-bound client and the `/api/adhoc/` endpoints, off by default. 3886 passed, 1 skipped; ruff passed.

## In progress

- #155 is implemented on `issue-155-llm-cli-runner`, PR #349 awaits review. Full tests (3932 passed, 1 skipped) and ruff passed locally; CI does not run for this branch. No real model call was made.

## Next step

- Review PR **#349** as `REVIEWER`. The PR lists its choices and risks.

## Open questions / decisions taken

- For the owner, before #342: how does the isolated `claude` process on the Pi sign in? It gets no credentials today, so a real run ends with `cli_failed`. Assumption of #155: credentials stay out until this is decided.
- Settled choices of #153 and #155 are in `docs/decisions.md`.

## Known pitfalls

- Never force-push `agents/adhoc-analysis`.
- Issue PRs target `agents/adhoc-analysis`, not the default branch; the reviewer closes issues manually after merging.
- CI does not run for PRs against `agents/adhoc-analysis` (the workflow lists other branches), so the local test run is the only gate.
- The full suite takes about 9 minutes with `uv run --locked --with pytest-xdist pytest -n 3 --ignore=tests/test_request_client.py`; run `tests/test_request_client.py` as its own process, which may run at the same time.
