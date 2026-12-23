---
next_role: WORKER
current_issue: 233
current_pr: null
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

## Done

- #232 – PR #320 merged into `agents/web-app` and the issue is closed. Technik › Momentum, Volatilität and Volumen draw their themes, including candles and the volume profile.

## In progress

- Nothing.

## Next step

- `WORKER` implements #233: heatmap and waterfall kinds, then Technik › Rendite & Risiko with comparison companies. That sub-area is still a placeholder: add it to `TECHNIK_THEMES` in `web/static/js/analysis.js` and the new kinds to `CHART_KINDS` in `theme.js` and `_panel_view` in `web/views/analysis.py`.
- For a full test run within the session limit see the #232 entry in `docs/decisions.md`.

## Open questions

- Handbook links on theme cards remain open.
