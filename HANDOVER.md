---
next_role: REVIEWER
current_issue: 342
current_pr: 368
integration_branch: agents/adhoc-analysis
issues: [153, 155, 156, 261, 264, 340, 341, 342]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #341 merged with PR #355 (merge commit `0e27cf7`): `analysis_scenarios.analysis_scenarios` turns a validated model answer into three temporary DCF scenarios and compares them with one price; `analysis_demo.demo_analysis` is the offline demo. 4081 passed, 1 skipped; ruff passed. Not wired into the web app yet.

## In progress

- #342 in PR #368 (branch `issue-342-adhoc-web-integration`): session valuation without a stored stock, assessments through the real inbox, three scenarios and their takeover into the preview. Full suite on `7418c41`: 4135 passed, 1 skipped, 1 failed (`test_adhoc_stays_out_of_the_poller_r2_and_the_database`, outdated fake result, fixed afterwards in the test only); ruff passed. The rerun of `tests/test_web_requests.py` was still running at this handover because the Pi was overloaded; its result is in the PR.

## Next step

- Review PR #368 against #342 as `REVIEWER`. It is the last issue of this run.

## Open questions / decisions taken

- For the owner: how does the isolated `claude` process on the Pi sign in? It gets no credentials today, so a real run ends with `cli_failed`. Assumption of #155 and #342: credentials stay out until this is decided.
- For the owner: a US listing whose issuer is not shown as US-based gets no reverse DCF (`listing_adr_possible`), because Yahoo rarely marks ADRs. Assumption of #340: rather block foreign common shares than value an ADR.
- For the owner: `issuer_kind_unknown` and `listing_adr_possible` block only the reverse DCF. In a session the explicit confirmation ("Kein Finanzunternehmen", "Stammaktie, kein ADR") decides. Assumption of #342.
- For the owner: confirmations survive a change of view inside the page, but not a reload. Assumption of #342 for "drop confirmations on navigation away from the session".
- For the owner: #356 (follow-up, not in this run). The skill never says which fiscal year "year 1" is, so a running, unreported year gets no growth; in the demo that is 3 to 7 % of the value per share.
- #350 (follow-up, not in this run): `validate_output` is quadratic and raises on some malformed values. Until it is fixed, every caller needs the runner's guard; `analysis_scenarios` already includes it.
- Settled choices of #153, #155, #156, #261, #264, #340, #341 and #342 are in `docs/decisions.md`.

## Known pitfalls

- Never force-push `agents/adhoc-analysis`.
- Issue PRs target `agents/adhoc-analysis`, not the default branch; the reviewer closes issues manually after merging.
- CI does not run for PRs against `agents/adhoc-analysis` (the workflow lists other branches), so the local test run is the only gate.
- The full suite takes 9 to 14 minutes with `uv run --locked --with pytest-xdist pytest -n 3 --ignore=tests/test_request_client.py`; run `tests/test_request_client.py` as its own process, which may run at the same time.
- A relay session ends after 30 minutes: commit and push early, and start the full suite in the background first.
- Browser check without root: `uv run --no-project --with playwright==1.65.3`, plus `apt-get download` and `dpkg -x` into a temp folder for the libraries `ldd` misses, set as `LD_LIBRARY_PATH`.
