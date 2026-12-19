---
next_role: REVIEWER
current_issue: 216
current_pr: 270
integration_branch: agents/pi-backend
issues: [192, 193, 195, 216, 217, 218, 209, 194, 196, 197, 198, 199, 210, 200, 201, 211, 202, 212, 203, 204, 205, 206, 213, 214, 207]
---

# HANDOVER

## Done

- #195 merged via PR #268 (`ThemeData`, `render_theme`, `slice_window`, `THEME_CONTROLS`; 17 themes converted with figures unchanged). Review fixes: chart values are validated before storage, marker-only panels and offset-bearing timestamps are handled, and the figure freezer keeps existing references. 2,637 tests and Ruff passed.

## In progress

- PR #270 (`issue-216-theme-data-figures`) implements #216: added `candle`, `heatmap`, `waterfall` and extended `scatter` hints (`SeriesData.kind`/`text`, `Marker.text`, `label_type`, `axis` token, `diverging_returns` scale) and converted themes 2, 4, 6, 11, 19, 23, 27 and 29 with pre-conversion references frozen in `tests/theme_figures.json` (theme 6 stored per currency/return-basis variant). `uv run --locked ruff check .` and `uv run --locked pytest` (2,683 passed) are green.

## Open questions / assumptions

- `THEME_CONTROLS[2]` was changed from `slice` to `values` because the `Ereignisse` table is row-numbered (`0..n-1`) rather than date-indexed and event bounds depend on the first trading day in the window.
- Theme 6 keeps the existing `build()` quirk where `quote_currency` replaces `"USD"` in `note` to match the frozen reference; #209 will replace theme 6 with the comparison overlay.

## Next step

- Reviewer reviews PR #270 against #216 acceptance criteria (AC1–AC4).
