---
next_role: WORKER
current_issue: 340
current_pr: null
integration_branch: agents/adhoc-analysis
issues: [153, 155, 156, 261, 264, 340, 341, 342]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #264 merged with PR #353 (merge commit `3d09771`): the bundle's price facts and the reverse-DCF spot use the last completed session. 4002 passed, 1 skipped; ruff passed. No browser check.

## In progress

- Nothing.

## Next step

- Implement #340 (Pi worker for temporary listings and public facts) as `WORKER`.

## Open questions / decisions taken

- For the owner, before #342: how does the isolated `claude` process on the Pi sign in? It gets no credentials today, so a real run ends with `cli_failed`. Assumption of #155: credentials stay out until this is decided.
- For #340: an ad-hoc ticker has no verified equity form, so since #261 its SEC filing events show „Aktienform ungeprüft“. The demo marks its invented company as a share. Do not infer the form.
- For #340: the snapshot needs `retrieved_at` (time of the price fetch) and a supported `exchange`; without them the bundle has no close (`calendar_incomplete`).
- #350 (follow-up, not in this run): `validate_output` is quadratic and raises on some malformed values. Until it is fixed, #341 needs the same guard as the runner.
- Settled choices of #153, #155, #156, #261 and #264 are in `docs/decisions.md`.

## Known pitfalls

- Never force-push `agents/adhoc-analysis`.
- Issue PRs target `agents/adhoc-analysis`, not the default branch; the reviewer closes issues manually after merging.
- CI does not run for PRs against `agents/adhoc-analysis` (the workflow lists other branches), so the local test run is the only gate.
- The full suite takes 9 to 14 minutes with `uv run --locked --with pytest-xdist pytest -n 3 --ignore=tests/test_request_client.py`; run `tests/test_request_client.py` as its own process, which may run at the same time.
- A relay session ends after 30 minutes: commit and push early, and start the full suite in the background first.
- Browser check without root: `uv run --no-project --with playwright==1.65.3`, plus `apt-get download` and `dpkg -x` into a temp folder for the libraries `ldd` misses, set as `LD_LIBRARY_PATH`.
