---
next_role: REVIEWER
current_issue: 183
current_pr: 246
integration_branch: agents/analysis-tabs
issues: [180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 149, 150, 215, 151, 152, 154]
---

# HANDOVER

## Done

- #182 merged into `agents/analysis-tabs` (PR #245, merge 51bd4b3).

## In progress

- #183 (remove the Indizes area and the Sheet-based index loader) is implemented in PR #246 (`issue-183-remove-indizes-area`, two commits: code and tests, docs). Local evidence on head 1f6d1d9: `uv run --locked ruff check .` is clean and `uv run --locked pytest -q` passes with 2,108 tests (2,105 before; 14 removed, 17 added).

## Next step

- Reviewer checks PR #246 against AC1 to AC6 of #183 and merges it into `agents/analysis-tabs` if it holds.
- Open for the reviewer: `IndexBundle` and `Constituent` stay in `indices.py` (domain types) instead of moving into the rendering module `index_detail.py` as the issue text suggests; the PR body explains why. Reject this if the issue text should win.
- `ci.yml` does not run for `agents/analysis-tabs`; use local `uv run --locked ruff check .` and `uv run --locked pytest` as the evidence.
