# Return tracking from a start day and Watchlist shares in the analysis

Epic: #594. Integration branch: `agents/depot-tracking`.

## Goal
The owner wants the return view of the Depot to start on a chosen day instead of on the first booking ever, including every comparison. Shares that are only on the Watchlist should reach the nightly analysis, which skips all of them today.

## Success criteria
- With a start day set, every figure, curve, calendar year, ETF comparison and sales statistic under Depot > Rendite covers only the time from that day on, and the view names the day.
- Without a start day all results stay exactly as they are.
- A Watchlist share whose listing is checked in `Instrumente` is registered for the nightly analysis even if the Watchlist has no type.

## Non-goals
- Deleting, changing or adding Sheet rows. The journal stays complete.
- Changes to Depot > Bestand ("seit Kauf"), Risiko (holding periods) or the FIFO ledger behind them.
- A date picker in the app, several start days, new comparison ETFs.
- Activation on hal, real provider calls, merge to `main`: separate steps by the owner.

## Constraints
- The start day is private configuration. No real booking dates, holdings or amounts in GitHub; tests use synthetic journals.
- Money stays exact `Decimal`. Realised plus open result equals the total gain.
- Keep the pauses, the single retry, the stop after five throttles and the three-hour budget of the analysis step.
- No new dependency and no database migration. Results stored before this epic still load.
- German UI and docs, English code and tests.

## Glossary
- **Start day**: the first day that counts, from `PORTFOLIO_PERFORMANCE_START`.
- **Opening holding**: units held from bookings before the start day.
- **Opening value**: opening units times the last EUR close before the start day.
- **Checked record**: a row of `Instrumente` with a date in `geprueft`.

## Learnings
- `performance._cut_at_start` reduces pre-`start` holdings via `build_ledger` without touching `ledger.py`: opening `TRANSFER_IN` rows use `\x00opening:<isin>` and carried in-transit `TRANSFER_OUT` rows use `\x01<txn_id>` so `(day, txn_id)` sorting places them ahead of normal bookings on `start`.
- `_journal_problem` runs on the full journal before any `start` check or cut, so invalid journals and `rejected_rows` keep their existing reasons even when `start > as_of`.
- `_dividends` has no special case for the start day: an opening `TRANSFER_IN` dated `start` earns dividends only for `ex_day > start`.
- `PORTFOLIO_PERFORMANCE_START` is read in `backend/settings.py` as `BackendSettings.performance_start` (`repr=False`, strict `YYYY-MM-DD`, errors omit the value) and flows through `daily.run_steps` into `refresh_depot_performance` for nightly, single-step (`depot-performance`), and `full` request runs.
- `backend/depot_performance.py:_active_scope` filters `names`, `estimated`, and `missing` (keeping `COMPARISON_ETFS`) to ISINs held at or traded from `start` on (via `_settled`, so in-transit transfers stay active) and recomputes `largest_estimated_share_percent` on `_settled(_cut_at_start(...))`, while `prices.problem` still checks all `prices.missing.values()`.
- `DepotPerformance.start: date | None = None` decodes older payloads without `start` as `None`; `src/portfolio_dashboard/demo_snapshot/manifest.json` stays without `source_times` per `#466` when refreshing the demo `core-*.sqlite.gz`.
- `web/views/depot_performance.py:_total_label` drives both `performance_view` KPI 0 and `total_result` (Depot > Bestand); `start_note` is omitted when `result.start is None` and rendered once directly below `Stand ...` by `web/static/js/depot-performance.js`.
- On this arm64 host, headless screenshots run via `~/.cache/ms-playwright/chromium_headless_shell-1255/chrome-headless-shell-linux-arm64/chrome-headless-shell` with `LD_LIBRARY_PATH=/home/cobajaschi/.local/lib/chromium-deps/root/usr/lib/aarch64-linux-gnu` and Node's native WebSocket CDP (Python `playwright` is not installed).
- `backend/daily.py:_register_companies` uses `checked_watchlist_record` (unique checked `Instrumente` row matching Yahoo symbol, venue and currency) to supply missing Watchlist types/`equity_form` and reject contradicting explicit Watchlist types.
- `keep_existing` in `_register_companies` reads `store.list_companies(db)` and requires `"watchlist" in prior.sources` plus `status is not WatchlistEntryStatus.METADATA_MISMATCH`, so `default`- or `depot`-only rows never gain `watchlist` without a loaded price.
- In `tests/test_backend_daily.py`, `_runs(db)` returns rows in random UUID order (`SELECT id FROM runs`); compare run IDs instead of indexing `_runs(db)[-1]`.
