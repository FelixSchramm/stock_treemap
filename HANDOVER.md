---
next_role: REVIEWER
current_issue: 261
current_pr: 352
integration_branch: agents/adhoc-analysis
issues: [153, 155, 156, 261, 264, 340, 341, 342]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #156 merged with PR #351 (merge commit `ce79584`): ad-hoc ticker and assessment views in the web app, demo only, with invented data. 3973 passed, 1 skipped; ruff passed; Chromium check at 390 and 1280 px in both themes passed.

## In progress

- #261 is implemented in PR #352 (branch `issue-261-sec-equity-form-gate`, `9aa5907`), waiting for review. 3985 passed, 1 skipped (request client tests run separately); ruff passed.

## Next step

- Review PR #352 as `REVIEWER`; the PR body holds the acceptance criteria and the reviewer brief. After merging, close #261 and continue with #264.

## Open questions / decisions taken

- For the owner, before #342: how does the isolated `claude` process on the Pi sign in? It gets no credentials today, so a real run ends with `cli_failed`. Assumption of #155: credentials stay out until this is decided.
- For #340: an ad-hoc ticker has no verified equity form, so since #261 its SEC filing events show „Aktienform ungeprüft“. The demo marks its invented company as a share. Do not infer the form.
- #350 (follow-up, not in this run): `validate_output` is quadratic and raises on some malformed values. Until it is fixed, #341 needs the same guard as the runner.
- Settled choices of #153, #155, #156 and #261 are in `docs/decisions.md`.

## Known pitfalls

- Never force-push `agents/adhoc-analysis`.
- Issue PRs target `agents/adhoc-analysis`, not the default branch; the reviewer closes issues manually after merging.
- CI does not run for PRs against `agents/adhoc-analysis` (the workflow lists other branches), so the local test run is the only gate.
- The full suite takes 11 to 14 minutes with `uv run --locked --with pytest-xdist pytest -n 3 --ignore=tests/test_request_client.py`; run `tests/test_request_client.py` as its own process, which may run at the same time.
- A relay session ends after 30 minutes: commit and push early, and start the full suite in the background first.
- Browser check without root: `uv run --no-project --with playwright==1.65.3`, plus `apt-get download` and `dpkg -x` into a temp folder for the libraries `ldd` misses, set as `LD_LIBRARY_PATH`.
