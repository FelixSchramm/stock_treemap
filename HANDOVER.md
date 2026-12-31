---
next_role: REVIEWER
current_issue: 510
current_pr: 638
integration_branch: agents/portfolio-api
issues: [510, 511, 512, 513, 514, 515, 516, 600]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- Issue **#510** implemented on `issue-510-journal-writer`, PR **#638** open targeting `agents/portfolio-api` (ruff clean; `tests/test_journal_writer.py` + `tests/test_watchlist_writer.py`: `29 passed in 2.19s`).

## Next step

- Review PR **#638** for issue **#510** as `REVIEWER`, wait for green GitHub CI (full pytest suite runs there per Pi memory rule), then merge into `agents/portfolio-api` and close #510 manually.

## Open questions / decisions taken

- Exact column headers of live `Käufe` and `Verkäufe` are not stored in the repo; `journal_writer.py` refuses writes to them (`tab_not_configured`) until explicit `TabPolicy` objects are supplied. Confirm live headers (and whether `Depot` uses `Investiert (EUR)` or `Investiert`) with the owner before activating live writes.
- Full local test suite was intentionally skipped per the Pi host memory rule; rely on GitHub CI for full-suite verification on PR #638.

## Known pitfalls

- Never force-push `agents/portfolio-api`.
- Issue PRs target `agents/portfolio-api`, not the default branch; the reviewer closes issues manually after merging.
