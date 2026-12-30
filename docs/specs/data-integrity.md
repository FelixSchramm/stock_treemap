# Correct and stable data in the Depot dashboard

Epic: #523. Integration branch: `agents/data-integrity`.

## Goal
Some figures are wrong while they look right, and pressing "Aktualisieren" in the morning replaces a good
nightly state with one that has gaps. When the epic is done, every shown figure is correct or "n. v." with a
reason, and a refresh never shows less than the run before it without a cause in the data.

## Success criteria
- No price target carries an unconfirmed currency, and no free cash flow is shown without verified capital expenditure.
- "Heute" of 24-hour markets refers to the previous close the provider names for the current contract.
- A refresh at any time of day keeps the periods, SMA200 and 52-week figures that the stored closes support.
- A live run that meets a short lock runs a little later; one that is skipped leaves a line in the journal.
- After a purchase and a full request, Rendite and Risiko include the new position.

## Non-goals
- Filling other gaps: Start curves, empty Fundamental cards, Watchlist types, home listings, a second price source.
- Closes the provider never delivered, and closes older than the 14 days kept in `live/closes`.
- The start dates of Woche, Monat and Jahr during a live day (#315), and #414.
- New columns, badges or layout changes; new schedules or timers; a snapshot schema change.
- Loading analysis data in a full request; the nightly run and epic #458 cover that.

## Constraints
- Baseline: `main` including epic #454. No new dependencies.
- No network access in tests. Synthetic instruments and values only: never real holdings, amounts, quantities
  or recorded provider responses.
- A missing or doubtful input gives "n. v." with an existing reason code, never a silent substitute.
- The backend runs on a Raspberry Pi: no additional price request per instrument. Allowed are one batched
  quote request in the markets step and the missing series of a new purchase.
- SQLite is used by the main thread only; market data is fetched in worker threads.
- User-facing texts and docs are German. A changed rule is changed in its document in the same PR, with one line
  in `docs/decisions.md`.

## Glossary
- **Run start** (`now`, `started`): the time a step begins. It decides which sessions are complete, nothing else.
- **Retrieval time**: `provenance.retrieved_at`, taken when the answer of one request arrived.
- **Completed close**: the close of a regular session that had ended at the retrieval time of its history.
- **Stored closes**: `Result("live", "", "closes")` of type `DailyCloses`, completed closes of the last 14 days per
  `ListingKey` (venue, Yahoo symbol, quote unit).
- **24-hour market**: a `MarketSymbol` with `calendar is None` (the four `ASSETS`).
- **Daily-bar index**: a symbol in `DAILY_BAR_INDICES`; it has a calendar but follows the provider's own bars.
- **Full request**: a run of kind `request` for `full`, started with "Aktualisieren".

## Learnings
- `tests/theme_figures.json` and `src/portfolio_dashboard/demo_snapshot/` cover non-US companies (`SAP.DE`, `9988.HK`) as well as `MSFT`; changes to non-US exploration output require updating both (regenerate the snapshot with `export_demo(DEMO_SNAPSHOT_DIR)`).
- Topic 16 (`Kurszieländerungen`) currency gating lives in `src/portfolio_dashboard/exploration/charts.py` (`_currencies`, `_compute`, `_apply_currency`) and reuses `US_VENUE_HOURS` from `exploration/data.py`.
- `BLOCKED_INDUSTRIES` lives in `src/portfolio_dashboard/exploration/data.py` and is shared by `backend/adhoc_facts.py` and topic 27 in `exploration/charts.py` (matches the prefix of `info["industryKey"]` before the first `-`).
- Annual FCF verification for topics 14, 22, 23 and 24 lives in `src/portfolio_dashboard/exploration/charts.py` (`_verified_fcf`, `_add_if_present`, `FCF_NOTE`) with the same `rtol=0.002`, `atol=1e6` and `abs(Capex)` rule as `cash()`; empty panels are omitted instead of failing the card.
- `src/portfolio_dashboard/backend/live.py` shares `_LOCK_WAIT_SECONDS = 120` with `backend/requests.py` and stays below `backend/__main__.py:_LIVE_TIMEOUT_SECONDS` (240s, covering lock wait plus run).
- `backend/__main__.py` configures `logging.basicConfig(level=logging.WARNING)`, so module-level `_LOG.warning(...)` lines in `backend/` reach the journal without extra logger setup; `.github/workflows/ci.yml` only triggers on `main`, `agents/integration` and `agents/batch-1`.
- Quote freshness checks use `provenance.retrieved_at` in both `market_data.py:_quote_from_metadata` (`invalid_quote_time`) and `price_periods.py:_live_quote` (`stale_quote`); `market_overview.load_quotes`, `IndexMarketData`, and `backend/markets.refresh_markets` take an injectable UTC `clock` for `YFinanceProvider` while `now` stays reserved for sessions, windows, period targets, and `MarketBundle.fetched_at`.
- `QuoteCache` keeps the original `retrieved_at` when serving cached provider values, and `Provenance.__post_init__` enforces timezone-aware `observed_at` and `retrieved_at`.
- `backend/live_data.py:yahoo_quotes` imports `_quiet_provider_logs` lazily inside the function so `app.py` runtime imports do not load `fundamentals_provider` (enforced by `tests/test_runtime_guard.py`).
- `backend/live_data.py:previous_close` reuses `market_data._number(..., positive=True)` for `regularMarketPreviousClose`; both `backend/markets.refresh_markets` (injectable `quote_fetch`) and `backend/live._change` gate 24-hour markets (`calendar is None`) on it with `missing_reference_close` and no daily-bar fallback.
- `tests/test_backend_markets.py` defines an autouse `no_live_quotes` fixture patching `markets.yahoo_quotes` to return `{}` so market tests stay offline.
- `backend/live_data.py` centralizes `load_daily_closes`, `complete_history` (`STORED_CLOSE_USED`, 0.5 % overlap check via multiplication against the latest earlier common day, `split_ratio=0`), and per-listing merge/14-day pruning in `save_daily_closes` (retains absent/unusable entries, removes wrong timezone/unit or empty usable updates).
- `local_source.build_local_coordinator` and `watchlist_refresh.build_local_watchlist_coordinator` accept keyword-only `provider_wrapper` (forwarding through `_SwitchableProvider` for Watchlist) so `backend/daily.py:_StoredCloseProvider` completes histories before calculation and `QuoteCache` storage.
- `tests/test_watchlist_refresh.py:FakeYahoo` supports `empty_closes` (dates returning `NaN` for `Close`), and `tests/test_backend_daily.py` captures real coordinators in `build_depot` forwarding `provider_wrapper`.
- `backend/live_data.py` exposes key-based `complete_listing_history(key, timezone, history, stored_closes, calendar)` and `save_listing_closes(db, day, histories)` for non-`EXCHANGES` listings; `complete_history` and `save_daily_closes` delegate to them.
- `market_overview.load_quotes` and `IndexMarketData` accept keyword-only `history_completer(key, timezone, history, calendar)` without importing `backend`; `market_overview._fetch` skips `calendar is None` (`ASSETS`) and `DAILY_BAR_INDICES`.
- 67 of 400 unique index member symbols appear in multiple indices; `backend/markets.py:refresh_markets` keeps an earlier usable history in `collected` if a later fetch fails transiently without a timezone/unit mismatch (a mismatch still overrides so `save_listing_closes` removes the stale entry).
- `backend/performance_prices.py:refresh_performance_prices` and `backend/depot_performance.py:refresh_depot_performance` accept `missing_only: bool = False`; `backend/daily.py:run_steps` sets `request_prices=True, missing_only=run.kind == "request"` so `full` requests skip instruments and comparison ETFs already stored for their current `(symbol, venue)` (even if stale) and fetch `EURUSD=X` lazily once only for missing US listings.
- `backend/requests.py:_STEPS["full"]` runs `depot-risk` directly after `depot-performance`, which reuses the newly stored price series and also refreshes Watchlist correlations while keeping the prior risk on failure.
- Full-request tests in `tests/test_backend_requests.py` keep `refresh_performance_prices` offline via `_stub_performance_yahoo` (patching `refresh_performance_prices.__kwdefaults__` for `ticker_factory` and `sleep` with `monkeypatch.setitem`).
- `price_periods.py:price_period_returns` handles `stale_quote` (including `observed > retrieved`) only on `Heute`; `Woche`, `Monat` and `Jahr` fall back to the last completed close (or `missing_current_close` / `calendar_incomplete` for unexpected newer bars), while every other quote reason still empties all four periods.
- `refresh.py:_listing_technicals`, `watchlist_refresh.py:_provider_entry` (`current_date` and `Kursstand` status text), and `market_overview.py:_fetch` read `current_price` and `current_date` from the first period with a non-None `current_price` instead of assuming `Heute` has one.
