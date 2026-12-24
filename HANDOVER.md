---
next_role: REVIEWER
current_issue: 238
current_pr: 326
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #237 – PR #325 merged into `agents/web-app` and the issue is closed. A tap on a row of „Innerer Wert“ shows the stored DCF detail (`GET /api/valuation/<identity>`). Review fix: a missing safety margin names its own reason.

## In progress

- #238 – PR #326 (`issue-238-web-requests`) is open: Tailnet guard for every `POST`, `/api/requests` and the header button „Aktualisieren“ with status. Full test suite and Ruff pass on `5850e6e`.

## Next step

- `REVIEWER` reviews PR #326 against #238.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- #241 has to set `DEPOT_INPUTS_DIR` for the web service and point `PORTFOLIO_SNAPSHOT_DIR` at the backend mirror (`DEPOT_SNAPSHOT_DIR`); otherwise „Aktualisieren“ is disabled or never gets a status.
- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- Handbook links on theme cards remain open.
- The web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`; no issue of the epic seems to cover it.
