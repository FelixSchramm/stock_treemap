---
next_role: REVIEWER
current_issue: 234
current_pr: 322
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #233 – PR #321 merged into `agents/web-app` and the issue is closed. The kit draws heatmaps and waterfalls; Technik › Rendite & Risiko shows its themes with comparison companies, so every Technik sub-area is drawn.

## In progress

- #234 – PR #322 (`issue-234-fundamental-themes`) awaits review: the four Fundamental sub-areas show their themes, and SEC documents open in a new tab. Test evidence and the Chromium check are in the PR body.

## Next step

- `REVIEWER` reviews PR #322.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- Handbook links on theme cards remain open.
- The web analysis tabs do not draw the key-figure row Streamlit shows above the themes, although `/api/analysis` sends `key_figures`; no issue of the epic seems to cover it.
