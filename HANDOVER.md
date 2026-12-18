---
next_role: REVIEWER
current_issue: 187
current_pr: 252
integration_branch: agents/analysis-tabs
issues: [180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 149, 150, 215, 151, 152, 154]
---

# HANDOVER

## Done

- #186 merged into `agents/analysis-tabs` (PR #250, merge `e3be97f`, reviewer fix `fea99c0`: reST docstrings); issue #186 closed. Local evidence: `uv run --locked ruff check .` clean, `uv run --locked pytest -q` 2140 passed. Open follow-up #251 (zone bands far outside the chart window stretch the y-axis of theme 30; pre-existing for supports).
- #185 merged into `agents/analysis-tabs` (PR #249, merge `0919331`); issue #185 closed.
- #184 merged into `agents/analysis-tabs` (PR #248, merge `4b9605c`); issue #184 closed.
- #183 merged into `agents/analysis-tabs` (PR #246); open follow-up #247.

## In progress

- #187 (Technik › Momentum: themes 31 RSI, 32 MACD, 33 Relative Stärke zum S&P 500) is implemented on `issue-187-momentum-theme`, PR #252 against `agents/analysis-tabs`, waiting for review. Worker evidence: `uv run --locked ruff check .` clean, `uv run --locked pytest -q` 2159 passed (2140 before, +19 tests); a final test-only tweak re-checked with `pytest tests/test_exploration.py tests/test_exploration_calculations.py tests/test_handbook.py` (98 passed). The decision line for #187 is in `docs/decisions.md` on the PR branch.

## Next step

- Reviewer reviews PR #252 against the acceptance criteria AC1-AC5 of #187 (each is mapped to a test in the PR body), fixes small findings on the PR branch, merges into `agents/analysis-tabs` and hands off to the worker for #188.
- `ci.yml` does not run for `agents/analysis-tabs`; use local `uv run --locked ruff check .` and `uv run --locked pytest` as the evidence.

## Open questions

- The 390 px layout for #184-#186 was not checked visually (no browser on the host); cards stack on narrow screens, the 13-field signal card ends with a single-field row, and band labels sit inside the right edge.
- Pre-existing, not touched by #187: in themes 5-8 and 13 the generic `USD` replacement at the end of `charts.build` rewrites the currency in the note to the listing currency (a EUR listing with the control set to USD shows "EUR · Gesamtrendite-Näherung ..."). Theme 33 avoids it with `money = None`; fixing the older themes needs its own issue.
- The 390 px layout of the Momentum cards was not checked visually either (no browser on the host); the cards use the existing two-column grid.
