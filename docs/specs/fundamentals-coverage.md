# Close the gaps in stored fundamentals

Epic: #458. Integration branch: `agents/fundamentals-coverage`. Baseline: `main` including epic #454.

## Goal
A coverage check on 30 December 2026 found annual income, balance and cash flow statements at the provider for 207 of 211 checked shares under their current symbol. The dashboard still shows gaps, because the nightly run fetches statements only on Sundays or after an earnings date. After this epic a new share is complete after the next nightly run and a failed dataset is retried the next day.

## Success criteria
- A share added midweek has statements after the next nightly run.
- A throttled run no longer leaves the same shares without data every time.
- US shares that are only on the Watchlist show SEC filings.
- The owner can fill the private fundamentals mapping from generated drafts.

## Non-goals
- Changes to the venues the Depot accepts (done in #454) and separate analysis symbols for home exchanges outside the US.
- Form 20-F, another data provider, parallel requests, changes to the Sheet.
- Activation on hal, real provider calls, merge to `main`: separate steps by the owner.

## Constraints
- Keep the pauses, the single retry after a throttle, the stop after five throttles and the three-hour budget of the analysis step.
- Tests are offline and synthetic. No real holdings, symbols of holdings or provider responses in GitHub.
- No new dependency and no database migration.
- German UI and docs, English code and tests.

## Glossary
- **Depot listing**: a verified German listing in EUR or, since #454, a verified US listing in USD.
- **Weekly dataset**: a name in `_WEEKLY` of `backend/analysis_data.py`.
- **Passing reason**: `yahoo_rate_limited`, `access_restricted`, `timeout` or `provider_error`.
- **Catch-up**: loading a weekly dataset outside its regular day.
- **Mapping**: the private TOML file behind `PORTFOLIO_FUNDAMENTALS_FILE`.

## Learnings
- `backend/analysis_data.py` defines `_PASSING_REASONS` from `FAILURE_ACCESS_RESTRICTED`, `FAILURE_TIMEOUT`, and `FAILURE_PROVIDER_ERROR` in `fundamentals_normalization.py` plus `"yahoo_rate_limited"`; `_record_reason` writes dataset failures with `status="failed"`, whereas step stops use `status="rate_limited"`, so checks against `fetches` use `attempt.status != "ok"`.
- Weekly catch-up age compares Berlin calendar dates (`day - attempt.attempted_at.astimezone(_BERLIN).date()`), and `store.latest_fetch` reads the `(key, name, attempted_at)` primary key prefix in descending order.
- `.github/workflows/ci.yml` does not run on `agents/fundamentals-coverage`; verify `uv run --locked ruff check .` and `uv run --locked pytest -q --disable-warnings -n 3` locally before merging.
- `refresh_analysis_data` sorts after `selected_companies(db, only, limit)` so `--limit` still selects by key before `_fetch_order` orders `"depot" in company.sources`, never-attempted, oldest `info` attempt (`store.latest_fetch`), then key; `daily.py` writes lowercase sources (`"depot"`, `"watchlist"`) and `store._record_fetch` enforces UTC-aware timestamps.
- In `backend/valuation.py`, `refresh_valuation` checks `ScenarioRepository.get(owner.identity)`, `_prior_entry`, and `_document_entry` before building the loader; stocks with `owner.identity.issues` or a `ScenarioConflict` stay out of `due`, and `_document_entry` requires both `_matches_owner` and `report.input_version.endswith(f"/{owner.owner_digest()}")`.
- Mapped valuation shares without a matching stored entry or scenario document are passed to `loader.load(..., refresh=True)` on any day; `FundamentalsLoader` backoff (`attempt.retry_after`) still throttles retries after failures.
- In `backend/daily.py`, `_register_companies` resolves Watchlist `equity_form` from `journal.tables.instruments` only when there is exactly one checked record (`verified_on is not None`) with that case-sensitive `yahoo_symbol` (matching `sheet_tables.verified_listings`), and it is a `STOCK` matching venue and currency with `equity_form` set; Depot listings are added first and keep precedence via `company.equity_form or equity_form`.
- `watchlist_sheet.py` uppercases `mapping.symbol` and `mapping.exchange`, whereas `sheet_tables.parse_tables` preserves `yahoo_symbol` case; `docs/ADHOC_ANALYSIS.md` describes ad-hoc tickers only, while `docs/EXPLORATION.md` and `src/portfolio_dashboard/handbook.md` describe the Watchlist SEC gate.
- `backend/fundamentals_drafts.py` reads `depot/bundle` and `depot/listings` strictly read-only (`mode=ro`, `autocommit=False`, rolled back) rather than `companies`, skips mapped (including dual-listed mapped via `any(owners.resolve(...))`), sold, ADR, ETF, derivative, unverified, and Watchlist-only positions, and writes exclusively via `O_CREAT | O_EXCL | O_NOFOLLOW` with `fchmod(fd, 0o600)`.
- `fundamentals-drafts` validates `financialCurrency` via `QuoteUnit(currency, Decimal(1))` (matching `ProviderExpectation.__post_init__`), reads `fiscal_year_end` from the latest date column of `income`, omits `source_symbol`, and leaves owner-judgment and missing fields as `# TODO:` comments so unedited output fails `parse_fundamental_subjects`.
- `docs/PI_BACKEND.md` (`### Fehlende Datensätze finden`) documents the read-only `sqlite3 -readonly "$DEPOT_DB_PATH"` query for missing core datasets (`info`, `income`, `balance`, `cash`, `valuation`, `earnings`); `tests/test_backend_analysis_data.py::test_documented_missing_datasets_query` extracts and runs that SQL block directly from the doc.
- `exploration/data.py:fetch_info` raises `metadata_mismatch` on symbol, `quoteType != "EQUITY"`, exchange, currency, or `scale != 1` (`analysis_data.py` catches `scale != 1` earlier as `unverified_listing`), whereas `backend/performance_prices.py` checks only `(symbol, exchangeName, currency)`.
