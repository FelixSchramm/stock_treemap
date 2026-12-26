# Cleanup: faster tests, consistent live quotes, special cases, ad-hoc analysis

Epic: #392. Integration branch: `agents/cleanup`.

## Goal
Remove known small defects of the private Pi web app and its nightly backend before anything new is built, and make
the test suite cheaper first, because every later issue runs it several times.

## Success criteria
- The full suite takes less time on the Pi with the same or a higher number of tests.
- A page never shows a live price beside a change, date or row that belongs to another state.
- Shortened trading days, percent cells in the Sheet and a wrong exchange time zone give a correct value or "n. v."
  with a reason.
- The web app says when the last backend run failed.

## Non-goals
- No new features, indicators, pages or data sources, no Sheet changes, no deployment.
- The Streamlit app will be retired soon, in a separate epic. Do not remove it here, do not improve it and do not add
  tests that only cover Streamlit. Where a shared function changes, keep Streamlit working with the smallest change.
- No relay branches in the GitHub CI; the suite runs on the Pi.

## Constraints
- The repository is public: synthetic data only, no real holdings, Sheet contents, provider responses, identifiers or
  credentials in code, tests, logs, issues or pull requests. No network calls in tests.
- Money, tax, locking, backup and privacy checks are never weakened to save time.
- The total number of tests must not drop; the relay stops if it does.
- `SNAPSHOT_SCHEMA` is 3 on `main`. If exported data change, raise it once to 4 in the first issue that needs it; later
  issues of this epic extend schema 4, which is not deployed before the epic ends. Schema 3 snapshots and live files
  must still load. Regenerate the demo snapshot with the command in `docs/PI_BACKEND.md`.
- Full suite: `uv run --locked pytest -q --disable-warnings -n 3`, one run at a time. No new runtime dependencies.
- German user interface and operator documents, English code and tests.

## Glossary
- **Daily state / core**: result of the nightly run, published as `core-<sha>.sqlite.gz` plus manifest.
- **Live state**: quotes between the nightly runs, published under `live/` with its own manifest.
- **Mirror**: local directory `DEPOT_SNAPSHOT_DIR` the web app reads; R2 holds the same files.
- **Reference close**: the close a change is measured against, e.g. the previous trading day for `Heute`.

## Learnings

- Tests get their own snapshot directory from `copy_demo_snapshot(target)` in `tests/conftest.py`, or `copy_snapshot(demo_export_dir, target)` for a fresh export. The `analysis/` files are read-only hard links; call `real_copy(path)` before writing into one.
- In tests `os.fsync` does nothing and `sqlite3.connect` runs with `synchronous = OFF`; subprocesses still sync. A damaged database must keep failing at its first use, not inside `connect`.
- The GitHub CI does not run for pull requests against `agents/cleanup`; the full suite on the Pi (about 6 minutes with `-n 3`) is the only check before a merge.
- `run_facts` binds `sleep=time.sleep` at import, so patching `time.sleep` has no effect: pass a fake `sleep`. The fixture `real_sleeps` in `tests/test_backend_adhoc.py` records real calls on the test thread.
- The frozen-figure test draws all four currency and return variants only for `VARIANT_THEMES` in `tests/theme_figures.py`; a theme that starts to depend on either control must be added there.
- `~/.config/depot-backend.env` is read by systemd and by bash `source`: values with spaces need double quotes. Every active line of the dotenv template in `docs/PI_BACKEND.md` must be a `<...>` placeholder (`tests/test_backend_ops.py`), so examples are comment lines.
- `_tokens` in `analysis_output.py` reads only 8 characters before and 16 after a number. A longer prefix rule or scale word needs a wider slice.
- `validate_output` reports malformed values as findings and should not raise; the 64 KiB cap and the exception guard in `backend/adhoc_llm.py` stay as a second line of defence.
- `first_year_end_after` in `valuation_detail.py` is the one rule for forecast year 1; the scenario editor, `analysis_scenarios` and the prompt note in `backend/adhoc_llm.py` all use it, with the UTC day as valuation date.
- A number in a driver rationale must be a driver value of the same scenario or a cited fact, otherwise the whole answer is rejected. A skill change that makes the model derive further numbers must tell it not to write them.
- A new skill version also changes `skill_version` of the demo in `web/views/adhoc.py`, `docs/ADHOC_ANALYSIS.md` and the version checks in `test_backend_adhoc_llm.py`, `test_web_analysis.py` and `test_web_js.py`.
- `WatchlistSheetsReader` in `watchlist_refresh.py` reads through `spreadsheets.get` (values plus number format); the depot import uses the `values` endpoint. Watchlist reader tests build responses with `cell()`, `grid()` and `payload()` in `tests/test_watchlist_refresh.py`.
- `SessionCalendar.close_on(day)` in `price_periods.py` is the closing time of a day; never compare a given day with `close_time`. `_library_sessions` in `local_source.py` supplies the early closes, `EARLY_CLOSE_SOURCES` names the library calendar for venues whose sessions the app computes itself.
- `SessionCalendar` is not stored; snapshots hold `TradingSession` times built by `_venue_sessions` in `backend/markets.py`. A half day that ends before the lunch break is over has no break there.
- `_listing_period_results` in `refresh.py` returns `_missing_periods(reason)` for every cause that rules out a whole listing. A new reason needs a label in both `_PERIOD_REASON_LABELS` and `_TECH_REASON_LABELS` in `treemap.py`, otherwise the row status says "Historie fehlt".
- `_change` in `backend/live.py` falls back to stored analysis prices (`_close_from_prices`) when `save_daily_closes` skipped a listing, and the live `Heute` replaces the reason of the daily run (#414).
- `refresh_markets` stores events through `economic_calendar.upcoming` plus the last `LOOKBACK_DAYS`; both apps filter them again with `upcoming` and `last_released` at the time of the page view. A wider view window needs a wider stored window.
- To test stored market data as the page shows it, run `daily.run_daily(settings, step="markets", clock=...)` and pass the stored bundle to `markets_view(bundle, period, now)` (`tests/test_backend_markets.py`). `demo_markets` builds its own events, so changes in `refresh_markets` do not change the demo snapshot.
- `_overlay_markets` in `snapshot_source.py` is the one place where live market prices meet the daily state; both apps read its result. With a live price it recomputes `Woche`, `Monat`, `Jahr`, `year_curve` and, through `group_breadth`, their breadth. The period start stays that of the daily run.
- `starts["Heute"]` of a market quote is still the date of the daily run beside a live price; `_curve` in `web/views/start.py` works around it.
- `_with_live_dax` in `tests/test_web_markets.py` merges one live DAX row into a snapshot directory; `_snapshot_with` changes the stored daily markets first.
- `SNAPSHOT_SCHEMA` is 4 since #290. Only schemas 4 and 3 load (`SUPPORTED_SCHEMAS` in `snapshot_source.py`), and a live manifest also needs `core_sha256` of the loaded core, so schema 3 live files are ignored (#291); tests use `SNAPSHOT_SCHEMA - 1` for the previous version, not a number.
- `_shown_depot` and `_shown_watchlist` in `tests/test_backend_live.py` apply the published live files to the stored daily bundle and return the rows the apps show.
- A new field with a default in `LivePrice` or another stored dataclass decodes from older rows; the older code rejects rows with an unknown field.
- `published_core` in `backend/r2.py` returns the last confirmed core only if it holds the stored daily results. Tests that change daily results must call `_publish_daily(path, publisher)` in `tests/test_backend_live.py` before a live run.
- `open_store` sets `autocommit = False`, so a plain `SELECT` keeps a read transaction open. Wrap reads before a slow network call in `with db:`; otherwise a write by a process without the backend lock (`alert`) makes the next write fail.
- `_run` in `backend/live.py` swallows every exception of `fetch`; a test that acts inside a fake `fetch` must check its effect afterwards.
- `write_run_status` in `backend/export.py` writes `run-<kind>.json` into the mirror; `SnapshotCoordinator.status` adds the files newer than every published run, and `_select_failed_run` decides what is shown. Only the directory source reads them, not R2 or the demo.
- Every page calls `SnapshotCoordinator.status`, so an exception in a reader used there breaks all pages. `_parse_generated_at` in `backend/verify.py` raises `OverflowError` for a timestamp outside the UTC range; it is no `ValueError`.
