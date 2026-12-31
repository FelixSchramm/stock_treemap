---
next_role: REVIEWER
current_issue: 518
current_pr: 629
integration_branch: agents/portfolio-mcp
issues: [517, 518, 519, 520, 521, 522, 599]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#517** – PR **#628** merged into `agents/portfolio-mcp` (`7c0b4c9`); issue closed. Private loopback-only MCP endpoint (`mcp==2.3.0`, API key guard, strict Host/Origin/1 MiB checks, German instructions, `get_status`, `deploy/depot-mcp.service.template`, `httpx2` compatibility in `report_access`). Full CI run `52978146729` green on `db63463`.

## In progress

- Issue **#518** – PR **#629** (`issue-518-depot-tools`, head `0d1a678`) open against `agents/portfolio-mcp`: adds `get_depot`, `get_performance`, `get_risk` and `list_transactions` with shared `{value, unit, as_of, reason}` shape, 60s cached Sheet journal reader, isolated Sheet failure handling and candidate lists for ambiguous names.

## Next step

- Review PR **#629** for issue **#518** as `REVIEWER`, verify GitHub CI is green on `0d1a678`, merge into `agents/portfolio-mcp` and close #518.

## Open questions / decisions taken

- Full pytest suite must never run locally on host `hal` (memory limit); run only affected test files sequentially without `-n` and rely on GitHub CI for the full suite.

## Known pitfalls

- Never force-push `agents/portfolio-mcp`.
- Issue PRs target `agents/portfolio-mcp`, not the default branch; the reviewer closes issues manually after merging.
