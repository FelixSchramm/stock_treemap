---
next_role: REVIEWER
current_issue: 222
current_pr: 306
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #221 – PR #304 merged as `c8f613e`: app shell with routes, `tokens.css`, status bar, manifest and icons, reload on deploy and detail sheet (`openSheet`/`closeSheet`, no caller yet). For `49a2c0d`, 3295 tests passed and ruff was clean.

## In progress

- #222 – PR #306 (branch `issue-222-api-depot`, `019d83e`): `GET /api/depot` is ready for review. 3319 tests passed (split run) and ruff was clean.

## Next step

- `REVIEWER`: review PR #306 against #222.

## Open questions / decisions taken

- The JSON API sends no `ETag`, so the cache in `api()` is unused until #303 (follow-up, not in the relay queue) is done.
- `/api/depot` does not serve the Streamlit count of positions above their SMA200 (not listed in #222, follows the filters); #223 or #242 decides.
- The app shell was checked in headless Chromium only, not on an iPhone or as a home-screen app.
- #242 takes screenshots with `chromium`, which is not installed on the Pi. Playwright's `chrome-headless-shell` in `~/.cache/ms-playwright` works with `LD_LIBRARY_PATH=~/.local/lib/chromium-deps/root/usr/lib/aarch64-linux-gnu`; #242 has to decide what to use.

## Known pitfalls

- Never force-push `agents/web-app`.
- Issue PRs target `agents/web-app`, not the default branch; the reviewer closes issues manually after merging.
- GitHub CI does not run for PRs to `agents/web-app` (#301), so local test and ruff runs are the only evidence.
- A full test run can fill `/tmp` (4 GB tmpfs) on the Pi and then fails with unrelated errors; run `mkdir -p ~/.cache/pytest-tmp && TMPDIR=$HOME/.cache/pytest-tmp uv run --locked pytest`. It takes 12 to 15 minutes, longer than one foreground command may run; split into 12 groups of test files, three at a time and each with its own `TMPDIR`, it took 7.
