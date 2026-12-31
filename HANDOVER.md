---
next_role: REVIEWER
current_issue: 512
current_pr: 640
integration_branch: agents/portfolio-api
issues: [510, 511, 512, 513, 514, 515, 516, 600]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#510** merged via PR **#638** (`18d129f`) into `agents/portfolio-api` and closed (CI run `53017622032` green for `1a55582`).
- Issue **#511** merged via PR **#639** (`362ef0e`) into `agents/portfolio-api` and closed (review fixes in `c9496d4`; CI run `53020968242` green for `c9496d4`).

## In progress

- Issue **#512** implemented on branch `issue-512-preview-confirm` (`ba12dbe`), PR **#640** open against `agents/portfolio-api` (awaiting CI + review).

## Next step

- Review PR **#640** for issue **#512** as `REVIEWER`, wait for green CI on the head commit, merge into `agents/portfolio-api` and close **#512**.

## Open questions / decisions taken

- Exact column headers of live `Käufe` and `Verkäufe` are not stored in the repo; `journal_writer.py` refuses writes to them (`tab_not_configured`) until explicit `TabPolicy` objects are supplied. Confirm live headers, whether `Depot` uses `Investiert (EUR)` or `Investiert` (plus how to match `Depot` rows without an `ISIN` column in `A:M`), and `REPORTS_OIDC_ISSUER`/`REPORTS_OIDC_OWNER_SUBJECT` (required by `_build_booking_service` for server-side grant binding) with the owner before activating live writes.

## Known pitfalls

- Never force-push `agents/portfolio-api`.
- Issue PRs target `agents/portfolio-api`, not the default branch; the reviewer closes issues manually after merging.
