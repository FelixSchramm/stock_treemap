---
next_role: REVIEWER
current_issue: 511
current_pr: 639
integration_branch: agents/portfolio-api
issues: [510, 511, 512, 513, 514, 515, 516, 600]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#510** merged via PR **#638** (`18d129f`) into `agents/portfolio-api` and closed (CI run `53017622032` green for `1a55582`).

## In progress

- Issue **#511** implemented on `issue-511-booking-plan` (`17375d7`), PR **#639** open against `agents/portfolio-api`.

## Next step

- Review PR **#639** (issue **#511**) as `REVIEWER`, wait for green GitHub CI on `17375d7`, merge into `agents/portfolio-api` and close #511.

## Open questions / decisions taken

- Exact column headers of live `Käufe` and `Verkäufe` are not stored in the repo; `journal_writer.py` refuses writes to them (`tab_not_configured`) until explicit `TabPolicy` objects are supplied. Confirm live headers (and whether `Depot` uses `Investiert (EUR)` or `Investiert`) with the owner before activating live writes.

## Known pitfalls

- Never force-push `agents/portfolio-api`.
- Issue PRs target `agents/portfolio-api`, not the default branch; the reviewer closes issues manually after merging.
