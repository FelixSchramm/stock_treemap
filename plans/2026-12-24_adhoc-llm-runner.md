# Plan: #155 opt-in CLI runner and output validation

1. `backend/adhoc.py`: request kind `assessment` with `facts_id` and `consent`; the web API
   keeps accepting `facts` only -> verify: malformed records count as absent, client refuses it.
2. `backend/adhoc_llm.py`: `run_assessment` checks flag, consent, session, expiry and listing
   against the originating facts request, then takes its own lock and counts the start
   -> verify: refusals start no process (fake `claude` script records each call).
3. One `claude` process: fixed arguments, no tools, allowlisted facts on standard input, empty
   temporary folder as `HOME`, minimal environment, process-group timeout -> verify: privacy
   markers, helper process gone after timeout and after success.
4. Store the answer only without blocking findings -> verify: malformed, unverified and valid answers.
5. `docs/ADHOC_ANALYSIS.md`: settings, limits, failure codes -> verify: full tests and ruff.
