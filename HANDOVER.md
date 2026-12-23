---
next_role: REVIEWER
current_issue: 223
current_pr: 307
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #222 – PR #306 merged as `53a61c4`: `GET /api/depot?period=…` serves the Depot view model (`web/views/depot.py`). For `f4ebe4c`, 3322 tests passed and ruff was clean.

## In progress

- #223 – PR #307 (`issue-223-treemap-depot-view`, head `a7a6fbc`) is open: SVG treemap kit (`web/static/kit/treemap.js`) and Depot view `#/depot` (`web/static/js/depot.js`). For `a7a6fbc`, 3348 tests passed and ruff was clean.

## Next step

- `REVIEWER`: review PR #307 against #223. The PR body maps each criterion to its test and lists the limits; the 390 px check in a real browser was done by hand.

## Open questions / decisions taken

- The JSON API sends no `ETag`, so the cache in `api()` is unused until #303 (follow-up, not in the relay queue) is done.
- `/api/depot` does not serve the Streamlit count of positions above their SMA200, and #223 does not show it; #242 decides.
- The Depot view does not show `filters.sort`, `table_notes` and `data_status` of `/api/depot` yet. Sorting belongs to the list of #224; that issue does not name the other two, so its worker has to place them.
- The app shell was checked in headless Chromium only, not on an iPhone or as a home-screen app.
- #242 takes screenshots with `chromium`, which is not installed on the Pi. Playwright's `chrome-headless-shell` in `~/.cache/ms-playwright` works with `LD_LIBRARY_PATH=~/.local/lib/chromium-deps/root/usr/lib/aarch64-linux-gnu`; #242 has to decide what to use.

## Known pitfalls

- Never force-push `agents/web-app`.
- Issue PRs target `agents/web-app`, not the default branch; the reviewer closes issues manually after merging.
- GitHub CI does not run for PRs to `agents/web-app` (#301), so local test and ruff runs are the only evidence.
- A full test run can fill `/tmp` (4 GB tmpfs) on the Pi and then fails with unrelated errors; run `mkdir -p ~/.cache/pytest-tmp && TMPDIR=$HOME/.cache/pytest-tmp uv run --locked pytest`. It takes 12 to 15 minutes, longer than one foreground command may run; split into 26 parts, four at a time and each with its own `TMPDIR`, it took 5 (split `test_exploration.py`, `test_dashboard.py`, `test_valuation_detail_ui.py` and `test_backend_export.py` by test function).
