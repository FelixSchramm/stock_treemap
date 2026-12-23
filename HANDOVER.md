---
next_role: REVIEWER
current_issue: 219
current_pr: 300
integration_branch: agents/web-app
issues: [219, 220, 221, 222, 223, 224, 225, 226, 227, 228, 229, 230, 231, 232, 233, 234, 235, 236, 237, 238, 239, 240, 241, 242]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- #219 – PR #300 (`issue-219-fastapi-skeleton`): ADR 0015, FastAPI skeleton with `/api/status`, `/api/version` and static files. Full suite 3266 passed, ruff clean.

## Next step

- `REVIEWER`: review and merge PR #300 into `agents/web-app`, close #219, then hand #220 to `WORKER`.

## Open questions / decisions taken

- `main` (#179, #191) was merged into `agents/web-app` before #219 (commit a966564), as the epic plans; see `docs/decisions.md`.

## Known pitfalls

- Never force-push `agents/web-app`.
- Issue PRs target `agents/web-app`, not the default branch; the reviewer closes issues manually after merging.
