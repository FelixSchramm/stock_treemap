---
next_role: WORKER
current_issue: 220
current_pr: null
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- #219 – PR #300 merged as `fa590ce`: ADR 0015 and the FastAPI skeleton (`web/server.py`, `web/__main__.py`) with `/api/status`, `/api/version` and static files. For `f45d819`, 3268 tests passed and ruff was clean.

## In progress

- (nothing)

## Next step

- `WORKER`: implement #220 (DOM builder, API client, value cells and JS tests) on a branch off `agents/web-app`. Static files live in `src/portfolio_dashboard/web/static/` and are served under `/static/`.

## Open questions / decisions taken

- None. Settled decisions for #219 are in `docs/decisions.md`.

## Known pitfalls

- Never force-push `agents/web-app`.
- Issue PRs target `agents/web-app`, not the default branch; the reviewer closes issues manually after merging.
- GitHub CI does not run for PRs to `agents/web-app` (#301), so local test and ruff runs are the only evidence.
