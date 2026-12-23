---
next_role: WORKER
current_issue: 221
current_pr: null
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #220 – PR #302 merged as `bf16189`: `el()`, `api()`, `renderCell()` and the JS test runner (`tests/js_runtime.py`, `tests/fake_dom.mjs`). For `40cfaa4`, 3280 tests passed and ruff was clean.

## In progress

- Nothing.

## Next step

- `WORKER`: implement #221 (app shell: navigation, CI theme, status bar, PWA manifest, reload on deploy) on a new branch off `agents/web-app`.

## Open questions / decisions taken

- The JSON API sends no `ETag`, so the cache in `api()` is unused until #303 (follow-up, not in the relay queue) is done.

## Known pitfalls

- Never force-push `agents/web-app`.
- Issue PRs target `agents/web-app`, not the default branch; the reviewer closes issues manually after merging.
- GitHub CI does not run for PRs to `agents/web-app` (#301), so local test and ruff runs are the only evidence.
- A full test run can fill `/tmp` (4 GB tmpfs) on the Pi and then fails with unrelated errors; run `mkdir -p ~/.cache/pytest-tmp && TMPDIR=$HOME/.cache/pytest-tmp uv run --locked pytest`.
