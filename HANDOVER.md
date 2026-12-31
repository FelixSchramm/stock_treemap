---
next_role: WORKER
current_issue: 600
current_pr: null
integration_branch: agents/portfolio-api
issues: [510, 511, 512, 513, 514, 515, 516, 600]
---

# HANDOVER

## Done

- Issues #510–#516 are merged and closed. PR #645 merged as `b6066ae` after CI run `53048421761` passed the full suite for `e5016fb`.

## In progress

- No active PR.

## Next step

- Implement issue #600 as `WORKER`.

## Open questions

- Before live writes, confirm the exact `Käufe` and `Verkäufe` headers, the `Depot` invested column and row matching without an `ISIN` column in `A:M`, and the owner binding (`REPORTS_OIDC_ISSUER` and `REPORTS_OIDC_OWNER_SUBJECT`).
