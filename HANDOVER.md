---
next_role: REVIEWER
current_issue: 595
current_pr: 623
integration_branch: agents/depot-tracking
issues: [595, 596, 597, 598]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Implemented issue **#595** on branch `issue-595-performance-start`, opened PR **#623** targeting `agents/depot-tracking`.

## In progress

- PR **#623** (issue **#595**): awaiting review and GitHub CI.

## Next step

- Review and merge PR **#623** (issue **#595**) as `REVIEWER`, wait for green GitHub CI, and close **#595** manually.

## Open questions / decisions taken

- Local host memory rule forbids running the full test suite locally; only `tests/test_performance.py` (`73 passed in 0.94s`) and `uv run --locked ruff check .` (`All checks passed!`) ran locally. Verify full suite in GitHub CI on PR #623.
- No special case was added in `_dividends`, so an opening `TRANSFER_IN` dated `start` earns dividends only for `ex_day > start` (not `ex_day == start`).

## Known pitfalls

- Never force-push `agents/depot-tracking`.
- Issue PRs target `agents/depot-tracking`, not the default branch; the reviewer closes issues manually after merging.
