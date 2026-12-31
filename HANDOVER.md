---
next_role: WORKER
current_issue: 519
current_pr: null
integration_branch: agents/portfolio-mcp
issues: [517, 518, 519, 520, 521, 522, 599]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#517** – PR **#628** merged into `agents/portfolio-mcp` (`7c0b4c9`); issue closed. Private loopback-only MCP endpoint (`mcp==2.3.0`, API key guard, strict Host/Origin/1 MiB checks, German instructions, `get_status`, `deploy/depot-mcp.service.template`, `httpx2` compatibility in `report_access`). Full CI run `52978146729` green on `db63463`.
- Issue **#518** – PR **#629** merged into `agents/portfolio-mcp` (`198caf6`); issue closed. Adds `get_depot`, `get_performance`, `get_risk` and `list_transactions` (`depot_tools.py`, shared `{value, unit, as_of, reason}` shape, 60s cached Sheet journal reader, isolated Sheet failure handling, candidate lists for ambiguous names, `demo_journal_result`). Reviewer fixes in `41791f6`; full CI run `52982497443` green on `41791f6`.

## In progress

- None.

## Next step

- Implement issue **#519** (*Read Watchlist, markets, analyses and reports over MCP*) as `WORKER` on a new branch off `agents/portfolio-mcp`.

## Open questions / decisions taken

- Full pytest suite must never run locally on host `hal` (memory limit); run only affected test files sequentially without `-n` and rely on GitHub CI for the full suite.

## Known pitfalls

- Never force-push `agents/portfolio-mcp`.
- Issue PRs target `agents/portfolio-mcp`, not the default branch; the reviewer closes issues manually after merging.
