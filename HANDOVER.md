---
next_role: REVIEWER
current_issue: 229
current_pr: 316
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #228 – PR #314 merged as `89d764b`: `GET /api/start`, view `#/start` and `web/static/kit/sparkline.js`. The review fixed the "Heute" sparkline, which started one session too early with a live file of a new trading day, and long reasons running over the neighbouring column. For `2a7b489`, 3519 tests passed (split run) and ruff was clean.

## In progress

- #229 – PR #316 (`issue-229-analysis-api`, head `5091d0c`): `GET /api/companies`, `/api/analysis/navigation` and `/api/analysis/<key>`; the choice of stored variants moved from the Streamlit view to `exploration/comparison.py` and `selection.py`. For `5091d0c`, 3548 tests passed (split run) and ruff was clean.

## Next step

- `REVIEWER`: review PR #316 (#229).

## Open questions / decisions taken

- The JSON API sends no `ETag`, so the cache in `api()` is unused until #303 (follow-up, not in the relay queue) is done.
- `/api/depot` does not serve the Streamlit count of positions above their SMA200, and #223 does not show it; #242 decides.
- The snapshot keeps events from the daily run to 14 days later only, so "Zuletzt veröffentlicht" stays empty in Streamlit and the web app and a later rate decision is missing. A fix changes the backend job, which the epic excludes; the owner decides on #312 (not in the relay queue).
- The web Märkte view has no trend curves for DAX, S&P 500, currencies and commodities (they are on `#/start` since #228) and no region nesting in the treemap (`docs/MARKETS_VIEW.md`); #242 decides whether parity needs them.
- #228 asks for a Zeitraum per tile, but the Streamlit tiles show a fixed year; the web tiles default to "Jahr" and keep the line with all periods. The other differences (line instead of area, no hover values, releases below the tiles) are in `docs/START_VIEW.md`; #242 decides whether parity needs a change.
- With a live file, Woche, Monat and Jahr of a market keep the change of the daily run while price and curve are live, in Streamlit and the web app; the owner decides on #315 (not in the relay queue).
- The web index detail has no index picker, no column sort and no area sparkline (`docs/MARKETS_VIEW.md`); #242 decides whether parity needs them.
- `/api/analysis/<key>` does not serve the handbook links of the theme cards (`HANDBOOK_SECTIONS` in `exploration/view.py`), because #229 does not list them; #231 or #240 has to add them for parity. The signal fields carry theirs.
- The line kit draws no legend (not in the scope of #227); the first chart with several series needs one.
- The app shell, Start, the position list, the sheet, the Watchlist, Märkte and the index detail were checked in headless Chromium only, not on an iPhone or as a home-screen app.
- The web Watchlist differs from Streamlit in four points (own Zeitraum choice, fixed heatmap height, no column header sort, no ticker on the tile; `docs/WATCHLIST_VIEW.md`); #242 decides whether parity needs them.
- #242 takes screenshots with `chromium`, which is not installed on the Pi. Playwright's `chrome-headless-shell` in `~/.cache/ms-playwright` works with `LD_LIBRARY_PATH=~/.local/lib/chromium-deps/root/usr/lib/aarch64-linux-gnu`; #242 has to decide what to use.

## Known pitfalls

- Never force-push `agents/web-app`.
- Issue PRs target `agents/web-app`, not the default branch; the reviewer closes issues manually after merging.
- GitHub CI does not run for PRs to `agents/web-app` (#301), so local test and ruff runs are the only evidence.
- A full test run can fill `/tmp` (4 GB tmpfs) on the Pi and then fails with unrelated errors; run `mkdir -p ~/.cache/pytest-tmp && TMPDIR=$HOME/.cache/pytest-tmp uv run --locked pytest`. It takes 12 to 15 minutes, longer than one foreground command may run. `python3 ~/.cache/pytest-tmp/run.py` from the repo root (outside git, if still there) runs all tests in 23 parts, four at a time and each with its own `TMPDIR`, in 5 minutes; the collected and passed counts on its last line must match.
- Import warnings carry the row of their own table (`DataWarning.field`); only `instrumente` rows identify a position.
- Split by function, `test_sensitivity_steps_do_not_trigger_the_widget_default_warning` can fail although nothing is broken: it needs an earlier test of its file (#308, not in the relay queue). Confirm with a run of the whole file `tests/test_valuation_detail_ui.py`.
- A relay CLI call is cut off after 1800 seconds, which ended the first #224 attempt before its push. Push early and run the split tests in the background.
- `gh pr edit` and a plain `gh issue view` fail on this repo (GraphQL "Projects (classic)" error); change a PR body with `gh api -X PATCH repos/FelixSchramm/stock_treemap/pulls/<n> -F body=@<file>` and read an issue with `gh issue view <n> --json title,body`.
