---
next_role: WORKER
current_issue: 235
current_pr: null
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #234 – PR #322 merged into `agents/web-app` and the issue is closed. Fundamental › Geschäft, Kapital & Bilanz, Bewertung and Meldungen show their themes, and SEC documents open in a new tab. „Innerer Wert“ stays a placeholder until #236.

## In progress

- Nothing.

## Next step

- `WORKER` starts #235 (Sentiment: Analysten, Ergebnisse & Erwartungen, Eigentümer & Insider, Optionen). `themed` in `web/static/js/analysis.js` still leaves out the Sentiment tab.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- Handbook links on theme cards remain open.
- The web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`; no issue of the epic seems to cover it.
