---
next_role: REVIEWER
current_issue: 600
current_pr: 647
integration_branch: agents/portfolio-api
issues: [510, 511, 512, 513, 514, 515, 516, 600]
---

# HANDOVER

## In progress

- PR #647 implements #600 at `69c2f6a`. All 44 targeted tests and Ruff passed locally. The full suite runs in GitHub CI.

## Next step

- Review PR #647 as `REVIEWER` and verify CI for the PR head.

## Open questions

- Before live writes, confirm the exact `Käufe` and `Verkäufe` headers, the `Depot` invested column and row matching without an `ISIN` column in `A:M`, and the owner binding (`REPORTS_OIDC_ISSUER` and `REPORTS_OIDC_OWNER_SUBJECT`).
