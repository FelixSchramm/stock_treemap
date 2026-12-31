---
next_role: REVIEWER
current_issue: 522
current_pr: 633
integration_branch: agents/portfolio-mcp
issues: [517, 518, 519, 520, 521, 522, 599]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#517** – PR **#628** merged into `agents/portfolio-mcp` (`7c0b4c9`); issue closed. Private loopback-only MCP endpoint (`mcp==2.3.0`, API key guard, strict Host/Origin/1 MiB checks, German instructions, `get_status`, `deploy/depot-mcp.service.template`, `httpx2` compatibility in `report_access`). Full CI run `52978146729` green on `db63463`.
- Issue **#518** – PR **#629** merged into `agents/portfolio-mcp` (`198caf6`); issue closed. Adds `get_depot`, `get_performance`, `get_risk` and `list_transactions` (`depot_tools.py`, shared `{value, unit, as_of, reason}` shape, 60s cached Sheet journal reader, isolated Sheet failure handling, candidate lists for ambiguous names, `demo_journal_result`). Reviewer fixes in `41791f6`; full CI run `52982497443` green on `41791f6`.
- Issue **#519** – PR **#630** merged into `agents/portfolio-mcp` (`ab00639`); issue closed. Adds `search_shares`, `list_watchlist`, `get_markets`, `get_share_analysis`, `list_reports` and `get_report` (`analysis_tools.py`, `REPORTS_DIR` read-only loader in `__main__.py`, external content markers, `docs/PORTFOLIO_MCP.md`). Reviewer fixes in `983b635`; full CI run `52986546339` green on `983b635`.
- Issue **#520** – PR **#631** merged into `agents/portfolio-mcp` (`02775c3`); issue closed. Adds `get_value_facts` and `start_fresh_load` (`value_facts.py`, `mcp_server/value_facts.py`, `yahoo_rate_limited` + `_RateLimitProxy` and optional `include_value_facts` hook in `backend/adhoc_facts.py`, `docs/PORTFOLIO_MCP.md`, `tests/test_mcp_value_facts.py`). Reviewer fixes in `3a2f4a7`; full CI run `52991725370` green on `3a2f4a7`.
- Issue **#521** – PR **#632** merged into `agents/portfolio-mcp` (`e93d0f4`); issue closed. Adds `calculate_dcf_cases` and `get_portfolio_fit` (`dcf_tools.py`, `_resolve_stored_share` / `FreshLoadService.raw_result` in `mcp_server/value_facts.py`, tool wiring in `server.py`, `docs/PORTFOLIO_MCP.md`, `tests/test_mcp_dcf_tools.py`). Reviewer fixes in `e9b299f`; full CI run `53001053077` green on `e9b299f`.

## In progress

- Issue **#522** – PR **#633** open against `agents/portfolio-mcp` (`74d19f5`). Adds `preview_report` and `save_report` (`mcp_server/report_tools.py`, `server.py`, `docs/PORTFOLIO_MCP.md`, `tests/test_mcp_report_tools.py`, `tests/test_mcp_server.py`).

## Next step

- Review PR **#633** for issue **#522** as `REVIEWER`, wait for green full CI on the PR head commit, merge into `agents/portfolio-mcp`, and close issue **#522**.

## Open questions / decisions taken

- Full pytest suite must never run locally on host `hal` (memory limit); run only affected test files sequentially without `-n` and rely on GitHub CI for the full suite.

## Known pitfalls

- Never force-push `agents/portfolio-mcp`.
- Issue PRs target `agents/portfolio-mcp`, not the default branch; the reviewer closes issues manually after merging.
