---
next_role: REVIEWER
current_issue: 221
current_pr: 304
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #220 – PR #302 merged as `bf16189`: `el()`, `api()`, `renderCell()` and the JS test runner (`tests/js_runtime.py`, `tests/fake_dom.mjs`). For `40cfaa4`, 3280 tests passed and ruff was clean.

## In progress

- #221 – PR #304 (`issue-221-app-shell`, `0cd131b`) is open against `agents/web-app`: app shell with routes, `tokens.css`, status bar, manifest and icons, reload on deploy and detail sheet. 3295 tests passed and ruff was clean.

## Next step

- `REVIEWER`: review PR #304 against the acceptance criteria of #221.

## Open questions / decisions taken

- The JSON API sends no `ETag`, so the cache in `api()` is unused until #303 (follow-up, not in the relay queue) is done.
- The app shell was checked in headless Chromium only, not on an iPhone or as a home-screen app.
- #242 takes screenshots with `chromium`, which is not installed on the Pi. Assumption: nothing is installed now; #242 has to deal with it.

## Known pitfalls

- Never force-push `agents/web-app`.
- Issue PRs target `agents/web-app`, not the default branch; the reviewer closes issues manually after merging.
- GitHub CI does not run for PRs to `agents/web-app` (#301), so local test and ruff runs are the only evidence.
- A full test run can fill `/tmp` (4 GB tmpfs) on the Pi and then fails with unrelated errors; run `mkdir -p ~/.cache/pytest-tmp && TMPDIR=$HOME/.cache/pytest-tmp uv run --locked pytest`. It takes about 12 minutes, longer than one foreground command may run.
