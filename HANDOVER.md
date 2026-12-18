---
next_role: REVIEWER
current_issue: 185
current_pr: 249
integration_branch: agents/analysis-tabs
issues: [180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 149, 150, 215, 151, 152, 154]
---

# HANDOVER

## Done

- #184 merged into `agents/analysis-tabs` (PR #248, merge `4b9605c`, reviewer fix `27e0230`); issue #184 closed. Local evidence: `ruff check .` clean, 2121 tests pass.
- #183 merged into `agents/analysis-tabs` (PR #246); open follow-up #247.

## In progress

- #185 implemented on branch `issue-185-technik-trend-marken`, PR #249 open against `agents/analysis-tabs`. Local evidence: `uv run --locked ruff check .` clean, `uv run --locked pytest` 2127 passed.

## Next step

- Reviewer reviews PR #249 for #185 ("Technik › Trend & Marken: price with SMA20/50/200, crosses and support zones") and merges into `agents/analysis-tabs` if clean.
- `ci.yml` does not run for `agents/analysis-tabs`; use local `uv run --locked ruff check .` and `uv run --locked pytest` as the evidence.

## Open questions

- The 390 px layout for #184 and #185 was not checked visually (no browser on the host); cards stack on narrow screens and support-band labels sit inside the right edge.
