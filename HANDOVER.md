---
next_role: REVIEWER
current_issue: 156
current_pr: 351
integration_branch: agents/adhoc-analysis
issues: [153, 155, 156, 261, 264, 340, 341, 342]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #155 merged with PR #349 (merge commit `45e42cc`): opt-in runner for model assessments in `backend/adhoc_llm.py`, off by default and not called by anything yet. 3934 passed, 1 skipped; ruff passed. No real model call was made.

## In progress

- #156: PR #351 (`issue-156-adhoc-demo-views`) is open and waits for review. Ruff passed; main suite 3895 passed, 1 skipped, 1 failed (`test_web_theme.py` MSFT, 60 s Node timeout under parallel load; the file alone: 9 passed); `test_request_client.py` 74 passed.

## Next step

- Review PR #351 as `REVIEWER`. The acceptance criteria are mapped to tests in the PR body.

## Open questions / decisions taken

- For the owner, before #342: how does the isolated `claude` process on the Pi sign in? It gets no credentials today, so a real run ends with `cli_failed`. Assumption of #155: credentials stay out until this is decided.
- #350 (follow-up, not in this run): `validate_output` is quadratic and raises on some malformed values. Until it is fixed, #341 needs the same guard as the runner.
- Settled choices of #153 and #155 are in `docs/decisions.md`.

## Known pitfalls

- Never force-push `agents/adhoc-analysis`.
- Issue PRs target `agents/adhoc-analysis`, not the default branch; the reviewer closes issues manually after merging.
- CI does not run for PRs against `agents/adhoc-analysis` (the workflow lists other branches), so the local test run is the only gate.
- The full suite takes about 11 minutes with `uv run --locked --with pytest-xdist pytest -n 3 --ignore=tests/test_request_client.py`; run `tests/test_request_client.py` as its own process, which may run at the same time.
- A relay session ends after 30 minutes: commit and push early, and start the full suite in the background first.
- Browser check without root: `uv run --no-project --with playwright==1.65.3`, plus `apt-get download` and `dpkg -x` into a temp folder for the libraries `ldd` misses, set as `LD_LIBRARY_PATH`.
