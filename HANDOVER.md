---
next_role: REVIEWER
current_issue: 153
current_pr: 348
integration_branch: agents/adhoc-analysis
issues: [153, 155, 156, 261, 264, 340, 341, 342]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing merged yet)

## In progress

- #153 is implemented on `issue-153-adhoc-request-contract`, PR #348 awaits review. Full tests (3886 passed, 1 skipped) and ruff passed locally; GitHub reports no checks for this branch.

## Next step

- Review PR **#348** as `REVIEWER`.

## Open questions / decisions taken

- None open for the owner. The PR lists its choices and risks.

## Known pitfalls

- Never force-push `agents/adhoc-analysis`.
- Issue PRs target `agents/adhoc-analysis`, not the default branch; the reviewer closes issues manually after merging.
- The full suite takes about 9 minutes with `uv run --locked --with pytest-xdist pytest -n 3 --ignore=tests/test_request_client.py`; run `tests/test_request_client.py` separately.
