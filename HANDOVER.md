---
next_role: REVIEWER
current_issue: 225
current_pr: 310
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #224 – PR #309 merged as `02c0da4`: position list and detail sheet of the web Depot (`web/static/js/positions.js`). For `53909e4`, 3358 tests passed and ruff was clean.

## In progress

- #225 – PR #310 (branch `issue-225-web-watchlist`, head `cb9288f`) is open for review. Ruff was clean and all 3384 tests passed on that commit.

## Next step

- `REVIEWER`: review PR #310 against #225. `24de7c6` only moves the parts Depot and Watchlist share into `web/static/js/view.js`; `cb9288f` adds the Watchlist.

## Open questions / decisions taken

- The JSON API sends no `ETag`, so the cache in `api()` is unused until #303 (follow-up, not in the relay queue) is done.
- `/api/depot` does not serve the Streamlit count of positions above their SMA200, and #223 does not show it; #242 decides.
- The app shell, the position list, the sheet and the Watchlist were checked in headless Chromium only, not on an iPhone or as a home-screen app.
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
- `gh pr edit` fails on this repo (GraphQL "Projects (classic)" error); change a PR body with `gh api -X PATCH repos/FelixSchramm/stock_treemap/pulls/<n> -F body=@<file>`.
