# Plan: #340 facts worker for temporary listings

1. `backend/adhoc_facts.py`: accept a ticker only if the Yahoo metadata confirm an equity on a
   known venue and currency -> verify: each refusal has its code and stops after the metadata.
2. Load through `exploration.data.fetch` and the SEC client, never infer an equity form or issuer
   kind -> verify: no filing events, company facts as dated evidence, no report set.
3. `analysis_bundle.py`: list company facts without a report set, take a reason that blocks the
   reverse DCF -> verify: bank, insurer, REIT and possible ADR have no rate and a German reason.
4. Job handling with its own lock, expiry and `interrupted` -> verify: stale, malformed and
   finished jobs cause no provider call.
5. Command `backend adhoc` without database, Sheet or R2 -> verify: file tree after success and failure.
6. `docs/ADHOC_ANALYSIS.md`: invocation, result, codes, cleanup -> verify: full tests and ruff.
