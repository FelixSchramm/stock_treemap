# Ad-hoc stock analysis with EDGAR data and LLM assessment

Epic: #148. Integration branch: `agents/analysis-tabs` (shared with #179, which runs first).

## Goal
Behind the login, the owner enters any supported ticker and gets within minutes a
value-investing analysis: verified figures (yfinance, plus SEC EDGAR for US issuers),
a DCF that also covers companies in an investment phase, and a qualitative
assessment with plausibility checks written by an LLM on the owner's Raspberry Pi.
Python computes every number; the LLM only assesses, cites and proposes drivers.

## Success criteria
- An ad-hoc ticker (e.g. `ORCL`) yields, without Sheet changes, a fact bundle, a
  reverse DCF and either a DCF value or an explicit blocking reason.
- For US issuers, EDGAR annual figures with filing date and accession number are the
  primary source; deviations from yfinance above 1 % are shown.
- "Analyse anfordern" creates a job in the jobs repo; the Pi worker stores a
  schema-valid result; the app shows it labelled as LLM assessment with sources,
  model and skill version.
- Every number in the LLM text matches a cited bundle fact (relative tolerance
  0.5 %) or carries a URL; otherwise it is flagged.
- An LLM scenario proposal is computed by the existing DCF and can be confirmed for
  the session.

## Non-goals
- EDGAR for non-US issuers; banks, insurers, REITs, ADRs.
- Peer or sector averages (later epic).
- Persisting ad-hoc tickers, confirmations or proposals beyond the session; any
  write to the Google Sheet.
- LLM calls from Streamlit Cloud or via paid API keys; the agent-relay cascade.
- Buy/sell recommendations.

## Constraints
- Jobs and results contain only public data (ticker, listing, bundle, LLM output),
  never holdings, cost basis, sheet IDs or credentials; tests assert this.
- Jobs repo is private and separate from this public repo. The app uses a
  fine-grained token (issues + contents, that repo only) from secrets; the Pi pulls,
  nothing connects to the Pi.
- LLM sandbox: web search/fetch only, no shell, no file writes, empty temp dir,
  env allowlist without GH_TOKEN, GITHUB_*, *_API_KEY, GOOGLE_*; timeout 15 min.
- SEC fair access: User-Agent from config, at most 10 requests/s, daily cache.
- Missing values stay "n. v." with a reason, never 0. Tests offline, synthetic only.
- UI texts and `docs/*.md` stay German; code, tests, commits, PRs in English.
- Decision Ladder: no new runtime dependency unless an issue names it.
- Navigation: epic #179 (`docs/specs/analysis-tabs.md`) replaced the areas "Analyse" and
  "Innerer Wert" with the tabs Technik, Fundamental and Sentiment; each issue names its tab and sub-area.

## Glossary
- **Fact bundle**: versioned JSON of all facts the LLM may use, each with `id`,
  value, unit, period, source and `as_of`.
- **Investment phase**: owner-set flag with a reason that allows negative historical
  FCFF when EBIT is positive in every year and sustainable FCFF_6 > 0.
- **Ad-hoc ticker**: Yahoo-verified listing entered in the session, not in the
  Depot or Watchlist.
- **Session confirmation**: owner confirmation of a suggested input, valid only for
  the current Streamlit session.
- **Jobs repo**: private GitHub repo used as queue (issues) and result store (files).
- **Driver set**: inputs the LLM may propose (revenue growth, EBIT margin, tax rate,
  D&A/capex/NWC ratios, WACC, g, ROIC); Python turns them into `ScenarioAssumptions`.
