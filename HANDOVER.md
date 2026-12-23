---
next_role: REVIEWER
current_issue: 235
current_pr: 323
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #234 – PR #322 merged into `agents/web-app` and the issue is closed. Fundamental › Geschäft, Kapital & Bilanz, Bewertung and Meldungen show their themes, and SEC documents open in a new tab. „Innerer Wert“ stays a placeholder until #236.

## In progress

- #235 – PR #323 (branch `issue-235-sentiment-themes`) is open against `agents/web-app`: the four Sentiment sub-areas show their themes, and the SVG kit leaves out category names that would overlap.

## Next step

- `REVIEWER` reviews PR #323.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- The snapshot has no retrieval date for analyst and option data; after a failed fetch the „Datenstand“ can be newer than these values (also in Streamlit).
- Handbook links on theme cards remain open.
- The web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`; no issue of the epic seems to cover it.
