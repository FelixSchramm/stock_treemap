---
next_role: REVIEWER
current_issue: 517
current_pr: 628
integration_branch: agents/portfolio-mcp
issues: [517, 518, 519, 520, 521, 522, 599]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- Issue **#517** – PR **#628** (`issue-517-mcp-endpoint`): private loopback-only MCP endpoint with `mcp==2.3.0`, API key guard, strict Host/Origin/1 MiB checks, German instructions, `get_status`, uninstalled unit template and offline tests.

## Next step

- Review PR **#628** for issue **#517** as `REVIEWER`; confirm GitHub CI (full test suite) is green before merging into `agents/portfolio-mcp`.

## Open questions / decisions taken

- Full pytest suite was not run locally due to the host memory limit; targeted tests (`tests/test_mcp_server.py`: 48 passed) and `ruff check .` passed.
- Unit template is stored as `deploy/systemd/depot-mcp.service.template` so `scripts/install_backend.sh` ignores it.

## Known pitfalls

- Never force-push `agents/portfolio-mcp`.
- Issue PRs target `agents/portfolio-mcp`, not the default branch; the reviewer closes issues manually after merging.
