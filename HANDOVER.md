---
next_role: REVIEWER
current_issue: 182
current_pr: 245
integration_branch: agents/analysis-tabs
issues: [180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 149, 150, 215, 151, 152, 154]
---

# HANDOVER

## Done

- #181 merged into `agents/analysis-tabs` (PR #244, merge 44c7f1e): Innerer Wert is the last sub-area of Fundamental. Full suite (2,099 passed) and Ruff are green on the tested head 43d5b5d.

## In progress

- #182 (Märkte: index level curve and index picker) is implemented in PR #245 (branch `issue-182-index-level-picker`, head 19f8f0e). Ruff is clean and the full suite passes (2,105 passed, +6 new tests in `tests/test_start_view.py`).

## Next step

- Reviewer checks PR #245 against AC1-AC5 of #182 and merges it into `agents/analysis-tabs` if clean.
- Open assumption: the moved `render_index_level` keeps `chart_type="area"` (pure move); AC1's "line chart" is read as the one-year curve.
- After the merge the next issue (#183) removes "Indizes"; `indices_view.render` still calls `start_view.render_index_level` until then.
