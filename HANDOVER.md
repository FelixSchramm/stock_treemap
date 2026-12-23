---
next_role: WORKER
current_issue: 237
current_pr: null
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #236 – PR #324 merged into `agents/web-app` and the issue is closed. „Innerer Wert“ shows KPIs, matrix and the filtered table. Review fix: „Bewertungsstand“ follows every answer.

## In progress

- Nothing.

## Next step

- `WORKER` starts #237 (stored DCF detail of a stock). The rows of `/api/valuation` do not carry `OverviewRow.detail_key` yet; a tap on a row opens its text lines in the detail sheet.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- Handbook links on theme cards remain open.
- The web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`; no issue of the epic seems to cover it.
