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
- `journal_source.py` holds the `JournalSource` protocol (`read_journal`, `watchlist_reader`, `read_leverage`) and `SheetsJournalSource`. `watchlist_reader` is `None` when the source has no watchlist. Sources are built in `local_source.py`, `watchlist_refresh.py`, `backend/daily.py` (`_load_leverage`) and `mcp_server/__main__.py`.
- The app imports `local_source.py` and `watchlist_refresh.py`, so `journal_source.py` imports `sheets_adapter` only inside functions or under `TYPE_CHECKING`. `tests/test_runtime_guard.py` fails otherwise.
- `backend/settings.py::validate_journal_source` is the one check of `PORTFOLIO_SOURCE`, used by `load_settings`, the MCP start (not with `--demo`) and `journal_db export`. It still refuses `journal_db`, and the export must stay usable once that changes.
- `DatabaseJournalSource(path, venues)` reads everything through `_read_database_snapshot`, which turns every read or decode error into `JournalDbError`. Extend that function for further journal tables so the one-snapshot rule and the error path stay in one place.
- The schema does not check number and date texts, and decode errors quote the stored value. Catch `ValueError` and `DecimalException` next to `sqlite3.Error` when reading rows, and never pass their text on.
- `source_row` from the database is a running number per table, not a Sheet row; use it only as a key within one read. `tests/test_journal_source_db.py` has the synthetic parity export and the normalizing helpers for comparing both sources.
