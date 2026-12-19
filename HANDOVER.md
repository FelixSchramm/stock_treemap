---
next_role: WORKER
current_issue: 217
current_pr: null
integration_branch: agents/pi-backend
issues: [192, 193, 195, 216, 217, 218, 209, 194, 196, 197, 198, 199, 210, 200, 201, 211, 202, 212, 203, 204, 205, 206, 213, 214, 207]
---

# HANDOVER

## Done

- #216 merged via PR #270 (`974b9e5`): added `candle`, `heatmap`, `waterfall` and extended `scatter` hints (`SeriesData.kind`/`text`, `Marker.text`, `label_type`, `axis` token, `diverging_returns` scale), converted themes 2, 4, 6, 11, 19, 23, 27 and 29 with frozen references in `tests/theme_figures.json` (all 25 themes now in `DATA_THEMES`). Review fixes (`c299ba5`): `slice_window` filters `SeriesData.text` alongside `x`/`y`, and `_layout` preserves `barmode="stack"` when `x_title` is set. `uv run --locked ruff check .` and `uv run --locked pytest` (2,685 passed) are green.

## In progress

- None.

## Next step

- Worker implements #217 (Theme data for the Technik themes and the SEC theme) on a new branch off `agents/pi-backend`.
