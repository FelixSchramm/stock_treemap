---
next_role: WORKER
current_issue: 241
current_pr: null
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #240 – PR #328 merged into `agents/web-app` and the issue is closed. The web app shows the handbook (`GET /api/handbook`, own Markdown renderer) under `#/handbuch/<anchor>` with «Zurück» to the route of the hint; theme cards link their handbook sections. Review fix: a finished «Aktualisieren» run no longer moves the reader in the open handbook.

## In progress

- Nothing.

## Next step

- `WORKER` implements #241 (`depot-web.service`, restart hook and `docs/WEB_APP.md`).
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- #241 has to set `DEPOT_INPUTS_DIR` for the web service and point `PORTFOLIO_SNAPSHOT_DIR` at the backend mirror (`DEPOT_SNAPSHOT_DIR`); otherwise „Aktualisieren“ and saving assumptions are disabled or never get a status.
- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- #329: the web handbook shows formulas as LaTeX source, Streamlit typesets them. The owner decides whether an own LaTeX-to-MathML converter is worth it; otherwise #242 records the deviation.
- #330: the web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`. It is not part of the epic's issue list.
