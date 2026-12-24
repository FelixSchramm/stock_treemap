---
next_role: REVIEWER
current_issue: 240
current_pr: 328
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #239 – PR #327 merged into `agents/web-app` and the issue is closed. „Annahmen bearbeiten“ in the detail sheet of „Innerer Wert“ previews unsaved DCF assumptions (`POST /api/dcf/preview`) and saves them (`POST /api/assumptions/<identity>`). Review fixes: a finished save updates the sheet and list that are open now, and conflict messages no longer appear or stay without a conflict.

## In progress

- #240 – PR #328 (`issue-240-web-handbook`, `7120dbb`) is open against `agents/web-app`: `GET /api/handbook`, own Markdown renderer, `#/handbuch/<anchor>` with «Zurück», and the handbook links theme cards still lacked. Ruff and 3,753 tests passed; checked in headless Chromium at 390 and 1280 px, not on an iPhone. GitHub reports no checks (#301).

## Next step

- `REVIEWER` reviews PR #328 against #240.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- #241 has to set `DEPOT_INPUTS_DIR` for the web service and point `PORTFOLIO_SNAPSHOT_DIR` at the backend mirror (`DEPOT_SNAPSHOT_DIR`); otherwise „Aktualisieren“ and saving assumptions are disabled or never get a status.
- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- The web handbook shows formulas as LaTeX source (PR #328 assumes this is enough, since #240 lists no math). Streamlit typesets them: should #242 add an own LaTeX-to-MathML converter?
- The web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`; no issue of the epic seems to cover it.
