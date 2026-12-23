---
next_role: REVIEWER
current_issue: 224
current_pr: 309
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #223 – PR #307 merged as `ff1b510`: SVG treemap kit (`web/static/kit/treemap.js`) and Depot view `#/depot` (`web/static/js/depot.js`). For `2f12960`, 3349 tests passed and ruff was clean.

## In progress

- #224 – PR #309 is open against `agents/web-app` (branch `issue-224-depot-list-detail-sheet`, head `0976558`): position list and detail sheet of the web Depot. At that commit 3358 tests passed and ruff was clean.

## Next step

- `REVIEWER`: review PR #309 against the acceptance criteria of #224; after merging, close #224 manually.

## Open questions / decisions taken

- The JSON API sends no `ETag`, so the cache in `api()` is unused until #303 (follow-up, not in the relay queue) is done.
- `/api/depot` does not serve the Streamlit count of positions above their SMA200, and #223 does not show it; #242 decides.
- The app shell, the position list and the sheet were checked in headless Chromium only, not on an iPhone or as a home-screen app.
- #242 takes screenshots with `chromium`, which is not installed on the Pi. Playwright's `chrome-headless-shell` in `~/.cache/ms-playwright` works with `LD_LIBRARY_PATH=~/.local/lib/chromium-deps/root/usr/lib/aarch64-linux-gnu`; #242 has to decide what to use.

## Known pitfalls

- Never force-push `agents/web-app`.
- Issue PRs target `agents/web-app`, not the default branch; the reviewer closes issues manually after merging.
- GitHub CI does not run for PRs to `agents/web-app` (#301), so local test and ruff runs are the only evidence.
- A full test run can fill `/tmp` (4 GB tmpfs) on the Pi and then fails with unrelated errors; run `mkdir -p ~/.cache/pytest-tmp && TMPDIR=$HOME/.cache/pytest-tmp uv run --locked pytest`. It takes 12 to 15 minutes, longer than one foreground command may run; split into 26 parts, four at a time and each with its own `TMPDIR`, it took 5 (split `test_exploration.py`, `test_dashboard.py`, `test_valuation_detail_ui.py` and `test_backend_export.py` by test function).
- Split by function, `test_sensitivity_steps_do_not_trigger_the_widget_default_warning` can fail although nothing is broken: it needs an earlier test of its file (#308, not in the relay queue). Confirm with a run of the whole file `tests/test_valuation_detail_ui.py`.
- A relay CLI call is cut off after 1800 seconds, which ended the first #224 attempt before its push. Push early and run the split tests in the background; `python3 ~/.cache/pytest-tmp/issue224/run/run.py` from the repo root does the split (if the file is still there) and took 5 minutes.
