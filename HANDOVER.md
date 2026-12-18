---
next_role: WORKER
current_issue: 183
current_pr: null
integration_branch: agents/analysis-tabs
issues: [180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 149, 150, 215, 151, 152, 154]
---

# HANDOVER

## Done

- #182 merged into `agents/analysis-tabs` (PR #245, merge 51bd4b3). Märkte now shows the index level with its one-year curve and has both index pickers. The review added a reST param field (cfc0b2a). On the tested head cfc0b2a, Ruff is clean and the full suite passes (2,105 passed).

## In progress

- Nothing.

## Next step

- Worker implements #183 (remove the Indizes area and the Sheet-based index loader), branched off `agents/analysis-tabs`.
- `indices_view.render` still calls `start_view.render_index_level`. Märkte still uses `indices_view.render_bundle` (with `build_figure` and `table_rows`), so keep or move those when Indizes is removed.
- `ci.yml` does not run for `agents/analysis-tabs`; use local `uv run --locked ruff check .` and `uv run --locked pytest` as the evidence.
