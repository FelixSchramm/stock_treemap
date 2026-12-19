---
next_role: WORKER
current_issue: 216
current_pr: null
integration_branch: agents/pi-backend
issues: [192, 193, 195, 216, 217, 218, 209, 194, 196, 197, 198, 199, 210, 200, 201, 211, 202, 212, 203, 204, 205, 206, 213, 214, 207]
---

# HANDOVER

## Done

- #195 merged via PR #268 (`ThemeData`, `render_theme`, `slice_window`, `THEME_CONTROLS`; 17 themes converted with figures unchanged). Review fixes: chart values are validated before storage, marker-only panels and offset-bearing timestamps are handled, and the figure freezer keeps existing references. 2,637 tests and Ruff passed.

## In progress

- Nothing.

## Next step

- Worker implements #216 (theme data for themes with own figures: candle, heatmap, waterfall, scatter) on a branch from `agents/pi-backend`. Freeze the new themes first: add them to `CONVERTED` in `tests/theme_figures.py` and run it on the unchanged code; it only adds missing references.
