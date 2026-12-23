---
next_role: REVIEWER
current_issue: 220
current_pr: 302
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #219 – PR #300 merged as `fa590ce`: ADR 0015 and the FastAPI skeleton (`web/server.py`, `web/__main__.py`) with `/api/status`, `/api/version` and static files. For `f45d819`, 3268 tests passed and ruff was clean.

## In progress

- #220 – PR #302 (`issue-220-js-foundation`) is open against `agents/web-app`: `el()`, `api()`, value cells and JS tests. 3279 tests passed and ruff was clean.

## Next step

- `REVIEWER`: review PR #302 against the acceptance criteria of #220.

## Open questions / decisions taken

- `/api/status` and `/api/version` send no `ETag`, and no open web-app issue mentions adding one, so the cache in `api()` is unused until an endpoint sends it. Assumption: the server stays unchanged in #220.

## Known pitfalls

- Never force-push `agents/web-app`.
- Issue PRs target `agents/web-app`, not the default branch; the reviewer closes issues manually after merging.
- GitHub CI does not run for PRs to `agents/web-app` (#301), so local test and ruff runs are the only evidence.
- A full test run can fill `/tmp` (4 GB tmpfs) on the Pi and then fails with unrelated errors; run `mkdir -p ~/.cache/pytest-tmp && TMPDIR=$HOME/.cache/pytest-tmp uv run --locked pytest`.
