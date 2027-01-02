# Portfolio journal in a database

Epic: #477. Integration branch: `agents/d1-journal`.

## Goal
Keep the complete portfolio journal in a small database that can replace the Sheet later. This epic builds the
database, a repeatable import, an exact comparison and an encrypted backup. Nothing in the dashboard uses it yet.

## Success criteria
- A frozen synthetic export is imported twice; the second run changes nothing.
- Holdings, open lots, cost and realized results are equal to the Sheet path, without tolerance.
- A correction never overwrites a booking; the old version stays readable.
- A backup is encrypted before it leaves the machine, and a restore is rehearsed by a command and a test.
- Without `JOURNAL_DB_FILE` the app behaves exactly as before.

## Non-goals
- Reading or booking in the dashboard, nightly job or MCP through the database (#478).
- Switching the source, a Cloudflare account, a remote D1 database or other users' depots.
- Data Vault, stored star tables, splits, dividends.

## Constraints
- Local SQLite through the standard library. SQL stays within what Cloudflare D1 accepts.
- Decimals are canonical text and `Decimal` in Python, never float. Dates are ISO text.
- `konto_id` is part of every owner table from the start, although only account `1` exists.
- FIFO is calculated only in `ledger.py`. Same-day order is by `txn_id`.
- The Sheet stays the source and is only read. No writes, no new scope.
- The repository is public: synthetic data only, no names, ISINs, amounts, paths or IDs of the owner in code, tests,
  logs, issues or PRs. Messages carry codes and row numbers.
- Workers never open the configured database, the real Sheet, real R2 or real keys.
- Code and issues in English; table names, messages to the owner and guides in German.

## Glossary
- **Journal**: all bookings and the instruments they refer to. The only source of truth.
- **Booking** (`buchung`): one event, identified by `konto_id` and `txn_id` (`T00011`).
- **Version** (`fassung`): state of a booking. A correction or removal adds the next version under the same number.
- **Valid booking**: highest version, unless it is a removal.
- **Star views**: read-only SQL views on the journal for analysis.
- **Frozen export**: JSON file with the Sheet cells of one moment, input of import and comparison.

## Learnings
- `journal_db/database.py` checks the location and enables foreign keys for both openers. `open_journal(path, create=...)` applies migrations. `open_current_journal(path, read_only=...)` requires the current schema and supports read-only comparisons. `configured_journal_path()` reads `JOURNAL_DB_FILE` and returns `None` while the feature is off.
- New tables are a new file `journal_db/migrations/NNNN_name.sql`, numbered without gaps and never changed after shipping; version 1 is empty. The runner owns the transaction. `tests/test_journal_db.py` checks every file against the D1 deny list and compiles all views and triggers.
- Tests that need their own migrations copy the shipped ones and patch `database._MIGRATIONS_DIR`. Every `JournalDbError` has a fixed German text without a path.
- `journal_db/bookings.py` has `JournalRepository(db, account_id=1)`. Writes run inside `with db:`; `_begin_write()` takes the write lock before the next number is read, so numbers stay distinct across connections. Refused bookings raise `BookingRejected` with `check.errors` or `check.warnings`; an unknown instrument is the error `unknown_instrument`.
- Append-only tables need triggers against `UPDATE` and `DELETE`, a check on `INSERT`, and `WITHOUT ROWID`: `INSERT OR REPLACE` fires no delete trigger and could otherwise remove a row by its `rowid`.
- `_decimal_text` writes canonical decimals (`10.10` becomes `10.1`, no exponent) and refuses floats. Records read from the database reuse the Sheet types (`InstrumentRecord`, `Transaction`) with source row 0. `instrument.isin` has no format check.
- `JournalRepository` also holds the other inputs: `manual_prices(isin)` returns one entry per day, newest day first and the undated one last; `derivative(isin)` returns `None` without a row; `add_instrument_without_isin` assigns `X-00001` and up, and triggers refuse `yahoo_symbol` and `geprueft` on these IDs.
- "Newest entry" is decided by the number assigned under the write lock, never by `erfasst_am`: the system clock can step back.
- An upgrade test copies the shipped migrations up to the version under test into its own folder, so a later migration does not break it.
- `journal_db/rules.py` has `check_booking` (pure, one change against `valid_bookings()`). It refuses only errors the change causes, so the database can still hold an instrument that `build_ledger` marks invalid. It builds the full ledger per call; a bulk import should check the resulting journal once.
- Every row in `buchung` needs `pruefwert` (`booking_check_value`), also in tests that insert with SQL. Equal bookings without a broker reference need `bestaetigt=True`.
- `anfrage_id` is unique per account over all versions and belongs to one request: a correction needs its own ID or `None`, never the one of the original booking.
- Migration `0005` has the star views `fakt_buchung`, `dim_instrument`, `dim_konto` and `dim_datum`. They read `buchung_gueltig`, never `buchung`, so superseded and removed versions stay out of every analysis. `stueck_signiert` is text with the sign; join instruments by `(konto_id, isin)`.
- The SQL examples in `docs/JOURNAL_DB.md`, section "Sternschema", are extracted and run by `tests/test_journal_db_views.py`; that section must hold exactly three `sql` blocks.
- `journal_db/frozen.py:load_export(path)` validates version 1 JSON and decodes fractional cells as `Decimal`. The raw rows live under `tables`; `watchlist_header_row` preserves the original row offset.
- `journal_db/sheet_import.py:import_frozen` previews or applies against one SQLite snapshot. Apply takes the writer lock before planning and appends booking versions after validating the final ledger.
- `journal_db/reconcile.py:reconcile_frozen` uses one read-only SQLite snapshot and the shared FIFO ledger. Matching invalid codes are counted separately for each instrument.
- `journal_db/reconcile.py:save_report` anchors publication to the validated private directory descriptor and links a complete mode-0600 file into a previously unused name.
- `journal_db/backup.py:backup_after_write(path)` runs after a committed write and raises `BackupError` with a fixed code; the caller reports it separately because the booking stays stored. Pending copies are `*.pending` files in `<JOURNAL_DB_FILE>.backups/`.
- Backup retention always keeps the newest copy, since no new one arrives without a booking. R2 bucket rules match by key prefix, so a rule on `backup/` would also cover `backup/journal/`.
- `restore` and `restore-check` migrate only a scratch copy, so backups from an older schema stay usable and the restored file keeps its saved schema.
