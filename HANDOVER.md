---
next_role: REVIEWER
current_issue: 149
current_pr: 257
integration_branch: agents/analysis-tabs
issues: [180, 181, 182, 183, 184, 185, 186, 187, 188, 189, 190, 149, 150, 215, 151, 152, 154]
---

# HANDOVER

## Done

- Opened PR #257 for #149 (branch `issue-149-edgar-client`): new `edgar.py` with `EdgarClient` (CIK lookup, `companyfacts`, exact User-Agent, process-wide 0.1 s throttle, sanitized statuses) and pure `normalize_company_facts` (EBIT, D&A with per-year fallback, capex, tax-rate suggestion, restatement hints). Also optional `SEC_USER_AGENT` in `config.py` and `docs/FUNDAMENTALS_EDGAR.md`. Ruff passes, 2,263 tests passed (40 new in `tests/test_edgar.py`, 1 new in `tests/test_config.py`).

## In progress

- PR #257 awaits review.

## Next step

- Review PR #257 against AC1 to AC6 of #149. On approval merge it and start #150.

## Open questions

- `normalize_company_facts` emits every annual period found. #150/#215 must choose the contiguous chain that goes into a report set, and add the daily cache from the spec.
- `tests/test_config.py::test_production_app_stays_closed_before_loading_any_rows[True]` times out (AppTest 3 s) when run alone on the Pi, also on the base branch. It passes in the full suite (5.0 s with a longer timeout). Not changed in #149.
- Visual verification at 390 px is still open for the Technik cards from #184–#189 (no screenshots in #190, see `docs/MOBILE_ACCESSIBILITY.md` section 11).
- #151 must add its Meldungen section to the handbook (6.2) and set ADR 0013 and its row in `docs/adr/README.md` to fully implemented.
