---
next_role: REVIEWER
current_issue: 340
current_pr: 354
integration_branch: agents/adhoc-analysis
issues: [153, 155, 156, 261, 264, 340, 341, 342]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #264 merged with PR #353 (merge commit `3d09771`): the bundle's price facts and the reverse-DCF spot use the last completed session. 4002 passed, 1 skipped; ruff passed. No browser check.

## In progress

- #340: PR #354 (`issue-340-adhoc-facts-worker`, head `69b926d`) is open. The full suite ran at `b9e0dc3` with one failure, fixed in the tests-only commit `69b926d`; the affected files pass (4049 passing in total), ruff passed. No second full run, no run against the real Yahoo or SEC.

## Next step

- Review PR #354 for #340 as `REVIEWER`.

## Open questions / decisions taken

- For the owner, before #342: how does the isolated `claude` process on the Pi sign in? It gets no credentials today, so a real run ends with `cli_failed`. Assumption of #155: credentials stay out until this is decided.
- For #342: the facts worker never confirms equity form or issuer kind, so its result has no report set and no filing events. The session has to confirm both and build the report set; `valuation.code` names the limitation. The web app cannot fetch, and the stored bundle holds the SEC company facts only as facts.
- For the owner: a US listing whose issuer is not shown as US-based gets no reverse DCF (`listing_adr_possible`), because Yahoo rarely marks ADRs. Assumption of #340: rather block foreign common shares than value an ADR.
- #350 (follow-up, not in this run): `validate_output` is quadratic and raises on some malformed values. Until it is fixed, #341 needs the same guard as the runner.
- Settled choices of #153, #155, #156, #261, #264 and #340 are in `docs/decisions.md`.

## Known pitfalls

- Never force-push `agents/adhoc-analysis`.
- Issue PRs target `agents/adhoc-analysis`, not the default branch; the reviewer closes issues manually after merging.
- CI does not run for PRs against `agents/adhoc-analysis` (the workflow lists other branches), so the local test run is the only gate.
- The full suite takes 9 to 14 minutes with `uv run --locked --with pytest-xdist pytest -n 3 --ignore=tests/test_request_client.py`; run `tests/test_request_client.py` as its own process, which may run at the same time.
- A relay session ends after 30 minutes: commit and push early, and start the full suite in the background first.
- Browser check without root: `uv run --no-project --with playwright==1.65.3`, plus `apt-get download` and `dpkg -x` into a temp folder for the libraries `ldd` misses, set as `LD_LIBRARY_PATH`.
