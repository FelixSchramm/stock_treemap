---
next_role: WORKER
current_issue: 150
current_pr: null
integration_branch: agents/analysis-tabs
issues: [180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 149, 150, 215, 151, 152, 154]
---

# HANDOVER

## Done

- #149 merged via PR #257 into `agents/analysis-tabs` (merge `3f8ec93`), issue closed. Reviewer fix `3a773ed`: no restatement hint when the newest filing reports conflicting values. Ruff passes, 2,263 tests passed.

## In progress

- Nothing.

## Next step

- Start #150 (EDGAR balance-sheet fields, share count, reconciliation with yfinance) on a branch off `agents/analysis-tabs`.

## Open questions

- `normalize_company_facts` emits every annual period found. #150/#215 must choose the contiguous chain that goes into a report set; the daily cache from the spec is #215 (AC1).
- `.github/workflows/ci.yml` does not trigger for PRs into `agents/analysis-tabs`, so PRs there show no checks; reviewers rely on the local `uv run --locked` runs. Owner decides whether to add the branch.
- `tests/test_config.py::test_production_app_stays_closed_before_loading_any_rows[True]` times out (AppTest 3 s) when run alone on the Pi, also on the base branch. It passes in the full suite (5.0 s with a longer timeout). Not changed in #149.
- Visual verification at 390 px is still open for the Technik cards from #184–#189 (no screenshots in #190, see `docs/MOBILE_ACCESSIBILITY.md` section 11).
- #151 must add its Meldungen section to the handbook (6.2) and set ADR 0013 and its row in `docs/adr/README.md` to fully implemented.
