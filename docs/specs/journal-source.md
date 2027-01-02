# Common journal source

Epic: #478. Integration branch: `agents/journal-source`.

## Goal
Nightly run, returns, risk, watchlist and the MCP service can read the journal from the Sheet or from the journal
database, and confirmed bookings can go to the database. The Sheet stays the source until the owner switches.

## Success criteria
- With default settings every result is the same as before.
- With the same data both sources give equal positions, cost, results, returns and risk.
- There is exactly one destination for changes at any time.
- A nightly comparison counts days without a difference; 28 in a row are required for the switch.
- The way back to the Sheet is rehearsed with synthetic data and loses no booking.

## Non-goals
- Switching the real source, turning bookings on, or creating files, keys, tabs or timers on the owner's system.
- Cloudflare D1, network databases, several users, a booking screen in the web app.
- Streamlit production mode, which keeps the Sheet.

## Constraints
- New behavior is off by default. Settings: `PORTFOLIO_SOURCE`, `JOURNAL_COMPARE_ENABLED`, `JOURNAL_SHEET_COPY_ENABLED`.
- FIFO and results are calculated only in `ledger.py`; both sources share `build_portfolio`.
- A failed read is never shown as an empty depot, and a missing price never as 0.
- The normal Sheet reader stays read-only. Only the copy and the existing booking writer use writer credentials.
- Migrations are additive; shipped files are never changed. See the learnings in `docs/specs/d1-journal.md`.
- The repository is public: synthetic data only. Messages, logs and alerts carry codes and counts, no names, ISINs,
  amounts, paths or IDs of the owner.
- Workers never open the configured database, the real Sheet, real R2 or real keys.
- Code and issues in English; messages to the owner and guides in German.

## Glossary
- **Source**: where the journal is read from, `google_sheets` or `journal_db`.
- **Active marker**: entry in the database that says since when it is the journal that accepts changes.
- **Clean day**: a day whose nightly comparison ran and found no difference.
- **Copy**: three tabs in the Sheet, written from the database and never read back.

## Learnings
- `journal_source.py` holds the `JournalSource` protocol (`read_journal`, `watchlist_reader`, `read_leverage`) and `SheetsJournalSource`. `watchlist_reader` is `None` when the source has no watchlist. `build_journal_source(config, venues, session=...)` selects the depot and leverage source for `local_source.py` and `backend/daily.py`; `mcp_server/__main__.py::_build_journal_reader` does it for MCP. `watchlist_refresh.py::build_local_watchlist_coordinator` does it for the watchlist.
- The app imports `local_source.py` and `watchlist_refresh.py`, so `journal_source.py` imports `sheets_adapter` only inside functions or under `TYPE_CHECKING`. `tests/test_runtime_guard.py` fails otherwise.
- `backend/settings.py::validate_journal_source` is the one check of `PORTFOLIO_SOURCE`, used by `load_settings`, the MCP start (not with `--demo`) and `journal_db export`. It returns the `SourceKind`. The export reads the Sheet with either selection.
- `DatabaseJournalSource(path, venues)` reads everything through `_read_database_snapshot`, which turns every read or decode error into `JournalDbError`. Extend that function for further journal tables so the one-snapshot rule and the error path stay in one place.
- The schema does not check number and date texts, and decode errors quote the stored value. Catch `ValueError` and `DecimalException` next to `sqlite3.Error` when reading rows, and never pass their text on.
- `source_row` from the database is a running number per table, not a Sheet row; use it only as a key within one read. `tests/test_journal_source_db.py` has the synthetic parity export and the normalizing helpers for comparing both sources.
- `mcp_server/__main__.py` wires `DatabaseBookingService` for `journal_db` with `JOURNAL_WRITES_ENABLED=1`. Its writes and `import --apply` check `journal_aktiv` under `BEGIN IMMEDIATE`. `DatabaseWatchlistChangeService` does the same for the watchlist.
- The daily run reads the database once: `run_steps` calls `DatabaseJournalSource.pin_snapshot()` in the depot step and passes that source to depot, watchlist and leverage. Hand further inputs of a run the same source instead of building a new one.
- `DEPOT_VENUES` covers only German and US exchanges; the watchlist is priced on all `watchlist_sheet.EXCHANGES`. `_build_watchlist_snapshot` merges both for `verified_listings` and maps through the Sheet parser's `_mapping`, so status and warnings stay equal.
- `price_gaps.py::choose_journal_price` picks the substitute price of a `journal_db` holding. `PortfolioRefreshCoordinator(stored_closes=None)` means Sheet rules, a mapping (also an empty one) means journal rules; only the daily run passes real closes.
- Substitutes carry `ValuationSource.STORED_CLOSE` or `JOURNAL_MANUAL` and one `JOURNAL_PRICE_NOTE` warning with the German text. Read it with `treemap.group_price_note`. A new source value needs a check of every place that names a source: `treemap.build_kpis`, `valuation_overview._price_label`, `backend/live.py`.
- Keep import warnings on positions of both sources: the parity test in `tests/test_backend_daily.py` compares complete positions, and a difference there is a finding, not a reason to loosen the test.
- `mcp_server/journal_db_booking.py::DatabaseBookingService._transaction` is the one way to the database for a change: it checks `journal_aktiv` under the same lock and turns every read or write error into a fixed `ToolError`. Use it for further changes.
- Booked previews are found again by the prefix `preview:<token hash>:` in `anfrage_id` (`JournalRepository.bookings_for_preview`), so a retry after a restart needs no process memory. The token hash, never the token, is stored.
- Helpers shared with the Sheet service can carry Sheet fields, such as `source_row` in `_serialize_affected_sale`; remove them from database answers. In a batch only references stored before the preview are skipped, a repeat inside the batch is an error.
- Every Sheet write goes through `journal_db/database.py::sheet_write_slot(path)`, which holds the SQLite write lock during the request and refuses while `journal_aktiv` is set or the file cannot be read at the current schema. Pass `journal_db_path` to every new Sheet writer that changes the journal or the watchlist.
- `watchlist.aktiv` marks membership: removed entries stay as rows, so read members with `JournalRepository.watchlist_entries()` and never count the table directly. `watchlist_kandidat` holds the listing of an entry without ISIN; the instrument itself stays without a quote mapping.
- Database corrections follow the rules in `correction_plan.py::plan_correction`. Check a new rule against it, and use the same error codes (`no_change`, `linked_transfer_manual`, `duplicate_broker_ref`).
- `journal_db/compare.py` holds the nightly comparison. `read_compare_status(db)` returns `clean_days`, `last_day` and `last_result` from `journal_vergleich`; reuse it for every check of the 28 days. Days without a comparison have no row, so check the age of `last_day` as well.
- When comparing both sources, leave out the row warnings of the watchlist and of `parse_tables`: live Sheet cells can hold `#N/A` without changing the depot. Warnings on positions stay part of the comparison.
- `backend/alerts.py` is loaded by the app through `snapshot_source.py`, so it must not import `journal_db.compare` or other modules that load `sheets_adapter`. Work that follows the published daily run catches every exception itself, because `run_steps` would record it as a failed run.
- `journal_db/sheet_copy.py::run_sheet_copy` writes the three copy tabs only while `journal_aktiv` is set, so it does not use `sheet_write_slot`. It never raises for database, configuration or transport errors and returns a `CopyOutcome` with a code. `validate_copy_range` guards every range.
- Work that reads the journal and then writes outside the database needs one lock around both steps. The copy uses `backend_lock` on `<journal>.copy`; the SQLite write lock would block bookings during a slow request.
- The MCP service and the nightly run read separate environment files (`depot-mcp.env`, `depot-backend.env`). Name both in the guide when a setting concerns both, and add each new setting to `.env.example`.
- `journal_db/switch.py` holds the switch. `journal_wechsel` stores the baseline of bookings, prices, watchlist and instruments. A new kind of change in the database needs its baseline, its export table and a place in `_state_digest`, or `deactivate` lets it get lost.
- Test the way back by entering the exported rows into the synthetic Sheet and running `compare_frozen_export`. It catches missing instruments, tickers and listings that checks on single cells miss.
- The Sheet accepts no internal IDs (`X-...`), and the database reader ignores listings of unverified instruments. Rows meant for the Sheet leave both out.
