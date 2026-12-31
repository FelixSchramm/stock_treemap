---
next_role: REVIEWER
current_issue: 515
current_pr: 644
integration_branch: agents/portfolio-api
issues: [510, 511, 512, 513, 514, 515, 516, 600]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#510** merged via PR **#638** (`18d129f`) into `agents/portfolio-api` and closed (CI run `53017622032` green for `1a55582`).
- Issue **#511** merged via PR **#639** (`362ef0e`) into `agents/portfolio-api` and closed (review fixes in `c9496d4`; CI run `53020968242` green for `c9496d4`).
- Issue **#512** merged via PR **#640** (`2b9b09e`) into `agents/portfolio-api` and closed (review fixes in `84683b3`; CI run `53027417833` green for `84683b3`; follow-up #641 opened for scanning beyond 1000 change-log rows).
- Issue **#513** merged via PR **#642** (`e90a203`) into `agents/portfolio-api` and closed (review fix in `52c7d4a`; CI run `53031360323` green for `52c7d4a`).
- Issue **#514** merged via PR **#643** (`d3314ad`) into `agents/portfolio-api` and closed (review fixes in `79d5d13`; CI run `53036109153` green for `79d5d13`).

## In progress

- Issue **#515** implemented on `issue-515-booking-corrections` (`91234a1`) with PR **#644** targeting `agents/portfolio-api` (`preview_correction`, `list_changes`, `preview_undo` committed via `commit_booking`; targeted offline tests and `ruff check .` passed; full suite runs on GitHub CI per host rule).

## Next step

- Review PR **#644** for issue **#515** as `REVIEWER`, wait for green GitHub CI on head `91234a1`, merge into `agents/portfolio-api`, and close **#515**.

## Open questions / decisions taken

- Exact column headers of live `Käufe` and `Verkäufe` are not stored in the repo; `journal_writer.py` refuses writes to them (`tab_not_configured`) until explicit `TabPolicy` objects are supplied. Confirm live headers, whether `Depot` uses `Investiert (EUR)` or `Investiert` (plus how to match `Depot` rows without an `ISIN` column in `A:M`), and `REPORTS_OIDC_ISSUER`/`REPORTS_OIDC_OWNER_SUBJECT` (required by `_build_booking_service` for server-side grant binding) with the owner before activating live writes.

## Known pitfalls

- Never force-push `agents/portfolio-api`.
- Issue PRs target `agents/portfolio-api`, not the default branch; the reviewer closes issues manually after merging.
