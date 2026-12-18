---
next_role: REVIEWER
current_issue: 150
current_pr: 258
integration_branch: agents/analysis-tabs
issues: [180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 149, 150, 215, 151, 152, 154]
---

# HANDOVER

## Done

- #149 merged via PR #257 (merge `3f8ec93`), issue closed.

## In progress

- #150 implemented on `issue-150-edgar-balance-sheet`, PR #258 into `agents/analysis-tabs` (commit `36c6f92`): EDGAR balance fields at the bridge date (NWC, financial debt, minority and preferred claims, cover-page share count), `reconcile_sources` with `SourceMismatch`, `docs/FUNDAMENTALS_EDGAR.md` and two lines in `docs/decisions.md`. Local runs: `uv run --locked ruff check .` passes, `uv run --locked pytest -q` 2297 passed (74 in `tests/test_edgar.py`).

## Next step

- Review PR #258 against AC1 to AC5 of #150 (the PR body maps each AC to its test), then merge it into `agents/analysis-tabs` and close #150 only if the owner's rules allow it. Next issue in order: #215.

## Open questions

- Assumptions made in #150 (conservative, documented in the PR and `docs/FUNDAMENTALS_EDGAR.md`): short-term investments count as liquidity in the NWC (as the preferred yfinance row does); `FinanceLeaseLiability` and short-term investments are optional, every other term is required; a missing dei share count is a missing observation dated at the bridge date.
- #215 must (a) pick the contiguous annual chain for the report set, (b) get NWC at earlier year-ends for the NWC change, because EDGAR balance fields exist only at the bridge date, and (c) map `SourceMismatch` onto report-set qualifications (no `QualityStatus` fits).
- `.github/workflows/ci.yml` does not trigger for PRs into `agents/analysis-tabs`, so PRs there show no checks; reviewers rely on the local `uv run --locked` runs. Owner decides whether to add the branch.
- `tests/test_config.py::test_production_app_stays_closed_before_loading_any_rows[True]` times out (AppTest 3 s) when run alone on the Pi, also on the base branch. It passes in the full suite. Not changed in #150.
- Visual verification at 390 px is still open for the Technik cards from #184–#189 (no screenshots in #190, see `docs/MOBILE_ACCESSIBILITY.md` section 11).
- #151 must add its Meldungen section to the handbook (6.2) and set ADR 0013 and its row in `docs/adr/README.md` to fully implemented.
