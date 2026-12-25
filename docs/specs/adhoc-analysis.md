# Ad-hoc analysis in the Pi web app

Epic #148 · Integration branch `agents/adhoc-analysis` · Baseline main `ec21ff8`.
Build on #149–#152, #154, #215 and the merged Pi backend and web app (#191, #208). Follow ADR 0014/0015.

## User journey
- Enter a supported equity without editing the Sheet. Review dated facts, reverse DCF and either a valuation or a specific limitation. Confirm assumptions for this session only.
- An optional, separately confirmed analysis explains public facts and proposes drivers. Python computes every scenario. Label generated statements, evidence and limitations. No recommendations.

## Boundaries
- Web code files requests and reads local results. Only the Pi fetches market data. Reuse request status and unsaved DCF preview patterns. No GitHub jobs repo, Streamlit changes, public hosting, real service changes or automatic deployment.
- Keep the existing POST guard including proxy rejection. Use a separate local inbox under DEPOT_INPUTS_DIR/adhoc and a private, local temporary result directory outside published snapshots. Only the originating session may read status or results. Use opaque request IDs plus a separate session capability, no data in URLs or logs. Never publish these jobs to R2.
- Max three ad-hoc listings in browser memory, oldest evicted. No Sheet, portfolio database, history or browser storage writes. Drop confirmations on navigation away from the session. Delete temporary files on expiry (at most 24 hours), reject expired reads immediately.
- Only allowlisted public listing facts may reach a model. Exclude positions, portfolio membership, personal assumptions, IDs and credentials. CLI off by default, explicit operator enablement and per-request consent required. No paid API or relay fallback. No real CLI in tests.
- Reject unsupported listings and mismatches. Missing values show German reasons. Do not infer identity or invent values.
- Synthetic fixtures only, German UI and operator docs, English code and tests. No new runtime dependency. Each intermediate commit must work with the feature disabled.

## Delivery order
Local request contract (#153), isolated runner (#155), demo UI (#156), SEC eligibility (#261), completed prices (#264), temporary Pi analysis, scenario conversion, end-to-end web integration. Only the last step connects the production route, still disabled until explicitly enabled.

## Learnings

- The web view of facts and model answers is `web/views/adhoc.py` (`facts_view`, `assessment_view`) with `web/static/js/adhoc.js`. `DemoAdhocClient` stands in for the inbox and the Pi in the demo.
- The controls appear only if `/api/companies` carries `adhoc`: in the demo and on a server with `ADHOC_ENABLED=1`.
- `validate_output` sets no upper bound for some drivers, such as `nwc_pct_revenue_change`. Code that formats accepted drivers must handle huge values itself; `analysis_scenarios` already does for the calculation.
- `exploration/data.py:sec_coverage_status` is the only gate for SEC filing events and needs `equity_form == "share"`. Company facts (`edgar_fundamentals`) are also fetched for an unknown form.
- `bundle_from_store` takes the SEC coverage from the company registry, not from the stored bundle metadata, which can be older.
- `analysis_bundle._completed_range` is the only source of the bundle's close, 52-week range and reverse-DCF spot. It needs an aware `retrieved_at` and an `exchange` from `watchlist_sheet.EXCHANGES`, otherwise the facts state `calendar_incomplete`.
- `retrieved_at` must be the time of the price fetch, not of a later step: a later time would let an open bar count as a completed close.
- `backend/adhoc_facts.py:run_facts` is the only consumer of `facts` jobs. Its result is `{"bundle", "valuation": {"code", "reason"}}`; the German texts of the codes are `DCF_BLOCKS` in `backend/adhoc.py`.
- Consumers index facts by `id` (`analysis_output.fact_index`), so ids must be unique. SEC company facts for a bundle therefore need `for_valuation=True`, which drops years with an ambiguous end date.
- `facts_view` shows only `SECTION_TITLES`; `fundamentals`, `dcf`, `reconciliation` and `data_quality` are in the bundle but not in the table.
- `analysis_scenarios.py:analysis_scenarios` is the only conversion of model drivers into DCF scenarios. It raises `AnalysisScenarioError` with a code before any calculation; their German texts are `PROPOSAL_FAILURES` in `web/views/adhoc.py`.
- It needs the bundle the model received, a report set for the same Yahoo symbol and a revenue fact for the report set's last fiscal year. Without `confirmed_at` and `confirmation_reference` every value is blocked; `confirmed_at` must not be after `policy.as_of`, otherwise `ScenarioAssumptions` raises `ValueError`.
- The shown margin of safety is `discount_to_model_percent` of the price comparison. `safety_margin` and the target price stay empty, because the model proposes none.
- `analysis_session.py:session_detail` rebuilds the temporary report from `statements` and the confirmations for every request; nothing keeps it. `confirmation_form` lists what a session must confirm.
- A draft fits a session report only by `data_version`. It must cover everything that identifies the report (ticker, retrieval, typed values), because the provider's report set id holds only the retrieval second.
