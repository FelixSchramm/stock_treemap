---
next_role: REVIEWER
current_issue: 599
current_pr: 636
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
- Issue **#522** – PR **#633** merged into `agents/portfolio-mcp` (`0359295`); issue closed. Adds `preview_report` and `save_report` (`mcp_server/report_tools.py`, `server.py`, `docs/PORTFOLIO_MCP.md`, `tests/test_mcp_report_tools.py`, `tests/test_mcp_server.py`). Reviewer fixes in `bf7ec34`; full CI run `53004807069` green on `bf7ec34`. Follow-ups: `#634` (strict JSON parsing over HTTP/SDK `pre_parse_json`) and `#635` (`deleted_replay` preview effect).

## In progress

- Issue **#599** – PR **#636** (`issue-599-skill-and-guide`, head `97cac6c`) open against `agents/portfolio-mcp`. Adds `skills/value-analysis/SKILL.md` (German value-analysis skill, rules, tool/field table and synthetic example with `+7,00 %` web deviation and confirmed `capex` gap), `docs/MCP_SERVER.md` (self-contained German setup/Funnel/Claude/rollback guide with placeholders only, linked from `docs/PI_BACKEND.md`) and `tests/test_mcp_skill_e2e.py` (offline AC1–AC4 checks including full ASGI end-to-end flow). Targeted tests (`4 passed`) and `ruff check .` passed; full suite runs in GitHub CI.

## Next step

- Review PR **#636** for issue **#599** as `REVIEWER`, wait for green full CI on `97cac6c`, merge into `agents/portfolio-mcp` and close `#599`.

## Open questions / decisions taken

- Full pytest suite must never run locally on host `hal` (memory limit); run only affected test files sequentially without `-n` and rely on GitHub CI for the full suite.

## Known pitfalls

- Never force-push `agents/portfolio-mcp`.
- Issue PRs target `agents/portfolio-mcp`, not the default branch; the reviewer closes issues manually after merging.
