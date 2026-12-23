---
next_role: REVIEWER
current_issue: 236
current_pr: 324
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #235 – PR #323 merged into `agents/web-app` and the issue is closed. All four Sentiment sub-areas show their themes. The SVG kit leaves out category names that would overlap, including names in capitals.

## In progress

- #236 – PR #324 (branch `issue-236-web-valuation-overview`) waits for review. „Innerer Wert“ shows KPIs, matrix and the filtered table. 3,644 tests and ruff passed; checked in headless Chromium, not on an iPhone.

## Next step

- `REVIEWER` reviews PR #324.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- Handbook links on theme cards remain open.
- The web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`; no issue of the epic seems to cover it.
