---
next_role: WORKER
current_issue: 215
current_pr: null
integration_branch: agents/analysis-tabs
issues: [180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 149, 150, 215, 151, 152, 154]
---

# HANDOVER

## Done

- #150 merged via PR #258 (merge `f777207`), issue closed. Reviewer fix `e725f73`: `reconcile_sources` matches period ends within ±10 days (`_aligned_end`, as on the yfinance path), so 52/53-week years have a yfinance counterpart. Local runs on `e725f73`: ruff passes, 2299 tests pass. #150 choices are in `docs/decisions.md` and `docs/FUNDAMENTALS_EDGAR.md`.

## In progress

- Nothing.

## Next step

- Start #215 (EDGAR loader wiring, cache and detail view) on a branch off `agents/analysis-tabs`.

## Open questions

- #215 must (a) pick the contiguous annual chain for the report set, (b) get NWC at earlier year-ends for the NWC change, because EDGAR balance fields exist only at the bridge date, (c) map `SourceMismatch` onto report-set qualifications (no `QualityStatus` fits), and (d) decide how EDGAR `MINORITY_CLAIMS`/`PREFERRED_CLAIMS` observations fit, since the yfinance path treats both as manual fields with the provider value only as a suggestion.
- `.github/workflows/ci.yml` does not trigger for PRs into `agents/analysis-tabs`, so PRs there show no checks; reviewers rely on the local `uv run --locked` runs. Owner decides whether to add the branch.
- `tests/test_config.py::test_production_app_stays_closed_before_loading_any_rows[True]` times out (AppTest 3 s) when run alone on the Pi, also on the base branch. It passes in the full suite.
- Visual verification at 390 px is still open for the Technik cards from #184–#189 (no screenshots in #190, see `docs/MOBILE_ACCESSIBILITY.md` section 11).
- #151 must add its Meldungen section to the handbook (6.2) and set ADR 0013 and its row in `docs/adr/README.md` to fully implemented.
