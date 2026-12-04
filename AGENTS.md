# AGENTS.md

Compact project context for coding agents (`claude`, `codex`, `agy`, ...).
Keep this short and current.

Coding standards and behavioral guidelines live in
[`CODING_RULES.md`](CODING_RULES.md); they apply to every session and every role.

## What this is

Depot-Dashboard: a private portfolio dashboard (Python 3.12, Streamlit, Plotly)
that shows a securities portfolio as a treemap by position size and price
performance, with traceable EUR valuation, explicit data quality ("n. v." with a
reason instead of silent zeros) and an FCFF-DCF core for intrinsic value. Entry
point `app.py`, domain logic in `src/portfolio_dashboard/` (pure, UI-independent
modules), tests in `tests/`. User-facing texts and docs are German.

- `README.md`: overview; `docs/DEVELOPMENT.md`: local development, runtime
  configuration, operating modes and owner check.
- `docs/*.md`: one document per feature or calculation rule; `docs/adr/`:
  architecture decisions; `PROJECT_PLAN.md`: plan and milestones.
- `PORTFOLIO_MODE=demo` (default) uses only synthetic data and needs no
  network, secrets or login. Production loads real data only after Google login
  and a server-side owner check.

The GitHub issues are the work plan; read the assigned issue and its
acceptance criteria before changing code. Relay runs are started with
`agent-relay` (`relay init`); the former Codex Cloud workflow
(`agent_architecture/`, removed 2026-12-04) is in the git history.

## Privacy and ownership (always)

- Use synthetic fixtures only. Never copy portfolio data, sheet links or IDs,
  positions, costs, holdings, account identifiers, credentials or real provider
  responses into code, tests, logs, issues, PRs or handovers.
- Keep auth before every real-data access path.
- Do not infer owner identity, OAuth credentials, product mappings, cost basis,
  hosting budget or publication permission; ask in the issue instead.
- Do not publish, deploy, change repository visibility, widen access, merge or
  close issues unless the owner explicitly asks for it. Never push directly to
  `main` or force-push.
