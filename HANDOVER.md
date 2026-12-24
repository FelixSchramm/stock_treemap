---
next_role: REVIEWER
current_issue: 239
current_pr: 327
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #238 – PR #326 merged into `agents/web-app` and the issue is closed. „Aktualisieren“ in the status bar files a request through `POST /api/requests` (Tailnet guard for every `POST`) and follows its status. The review only added tests.

## In progress

- #239 – PR #327 (`issue-239-dcf-editor`, DCF editor with live preview and save) waits for review.

## Next step

- `REVIEWER` reviews PR #327 against `agents/web-app`.
- The full run had one failure (CSS phone rule); after the fix only the test files reading the static files were rerun (132 passed). See the PR body.

## Open questions

- #241 has to set `DEPOT_INPUTS_DIR` for the web service and point `PORTFOLIO_SNAPSHOT_DIR` at the backend mirror (`DEPOT_SNAPSHOT_DIR`); otherwise „Aktualisieren“ and saving assumptions are disabled or never get a status.
- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- Handbook links on theme cards remain open.
- The web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`; no issue of the epic seems to cover it.
