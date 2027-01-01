# Record, correct and undo bookings over MCP with preview and confirmation

Epic: #481. Integration branch: `agents/portfolio-api`.

## Goal
The owner sends Claude a receipt, screenshot or CSV. Claude shows an exact preview, and after a "Ja" in the chat the booking is in the Sheet. Corrections and Watchlist changes work the same way. The Sheet stays the only journal.

## Success criteria
- A confirmed preview is written exactly once, also after a lost response or a repeated call.
- Nothing is written without a preview, or if the journal changed since the preview.
- Every change is logged with its state before and after, and a correction can be undone.
- The Sheet looks as if the booking had been entered by hand under the rules used so far.

## Non-goals
- Broker orders, D1, several users, a booking screen in the web app, other Sheet layouts.
- Confirming a listing (`geprueft`) or guessing an ISIN.
- Real Sheets access, credentials, activation on hal, merge to `main`: separate steps by the owner.

## Constraints
- Off by default with its own switch, separate from the read tools. Separate writer credentials; the normal reader stays read-only.
- Fixed workbook, tabs, headers and columns. Formulas are never overwritten, least of all the quantity column of the Depot tab.
- One writer at a time on hal. All cells of one booking go out in one request.
- Exact `Decimal` amounts. Validation reuses `sheet_tables.py` and `ledger.py`.
- No holdings, amounts or keys in logs, tests or GitHub. Tests are offline with synthetic data. No new dependency.
- German user-facing texts and docs, English code and tests.

## Glossary
- **Journal**: the tab `Transaktionen`, source of all quantities.
- **Side tabs**: `Käufe`, `Verkäufe` and the column `Investiert` of the Depot tab, which the owner's Sheet formulas use.
- **Preview**: a checked plan of all cell changes with a token.
- **Token**: single-use, valid ten minutes, bound to the exact plan and to the journal state it was made from.

## Learnings
- `src/portfolio_dashboard/journal_writer.py` provides `SheetsJournalWriter` (opt-in via `JOURNAL_WRITES_ENABLED=1`, single `RAW` `values:batchUpdate`, no `values.append`) and `SqliteJournalChangeLog` (`journal_change_log.sqlite3`, mode `0600` in `0700` dir, `geplant`/`geschrieben`/`unklar`); `FakeSheetsSession` in `watchlist_writer.py` supports `apply_only_first_entries` and preserves `effectiveFormat` on POST.
- Exact live headers for `Käufe` and `Verkäufe` are absent from the repo, so `journal_writer.py` refuses writes to them (`tab_not_configured`) until explicit `TabPolicy` objects are supplied; `Depot` defaults to `Investiert (EUR)` from `sheet_parser.SHEET_HEADERS` and permanently forbids `Anzahl` and row inserts.
- `reconcile()` keeps `unklar` records with hint `formula_not_preserved` sticky (the original formula text is not persisted), and `apply()` retries of `geplant` records keep the existing hint when blocked by an unrelated non-empty cell.
- `src/portfolio_dashboard/booking_plan.py` provides the pure planner `plan_booking` (reusing `ledger.py`, `sheet_tables.py` and `journal_writer.py` types) and emits side-tab `RowChange`s for `Käufe`/`Verkäufe` only when given an explicit `SideTabTarget`; documented in `docs/BOOKING_PLAN.md`.
- `plan_booking` validates `trade.day` against `date_to_serial` after the future-day check (`invalid_day` instead of uncaught `ValueError`) and checks `build_ledger(existing_transactions).invalid` when `full_ledger` fails so backdated trades report `existing_journal_invalid` instead of blaming the planned trade.
- `src/portfolio_dashboard/mcp_server/booking_tools.py` provides `BookingService` (`preview_booking` and token-only `commit_booking`), registered in `mcp_server/server.py` and wired fail-closed by `_build_booking_service` in `mcp_server/__main__.py` (`JOURNAL_WRITES_ENABLED=1`, separate writer key, `JOURNAL_CHANGE_LOG_DIR`, `REPORTS_OIDC_*`); documented in `docs/BOOKING_MCP.md`.
- `skills/value-analysis/SKILL.md` lists every MCP tool from `tools/list`, and `tests/test_mcp_skill_e2e.py` asserts they stay in sync; adding or renaming an MCP tool requires updating both.
- `BookingService` strips `CellKind.EMPTY` entries from `APPEND_EMPTY` rows before calling `SheetsJournalWriter.apply()`, hashes full value+formula grids for mismatch refusal (`"Bitte neue Vorschau"`), and clears preview payload figures / marks read-back unverified when `parse_tables` flags the target ISIN in `incomplete`.
- `BookingService.preview_bookings(rows)` (up to `MAX_BATCH_ROWS = 50`) plans rows in `(date, input_index)` order inside one `_BookingPreviewRecord` tuple, suppresses `possible_duplicate` only when every matching row carries a distinct non-empty `broker_ref` (leaving `booking_plan.py` unchanged), and commits all planned rows in a single `values:batchUpdate` POST with deep-copied cached results.
- Batch `broker_ref` skip matching reuses `booking_plan._resolve_amount` and `ledger.INFLOWS` to verify resolved EUR amount, sale tax, and valid inflow fields before skipping; non-matching rows fall through to `plan_booking` so conflicts and invalid fields report consistently.
- `src/portfolio_dashboard/depot_row_plan.py` handles pure formula shifting/adaptation and `Depot` position-block detection (`>= row 10`, inserting at `block.last_row`, refusing single-row blocks); `SheetsJournalWriter.apply_with_depot_insert` sends one atomic `spreadsheets:batchUpdate` (`insertDimension` + typed `updateCells`) with `CellKind.FORMULA` allowed only for copied formulas and `geprueft` kept empty.
- Whenever `BookingPreviewRecord.depot_insert` is set, `commit_booking` must re-read `_NEW_POSITION_TABS` (all 4 tabs, even when `Kurse_manuell` already exists and is skipped) so the fingerprint matches preview; follow-up batch rows for `created_new_isin` keep non-formula `Investiert` synced from `plan.effect.invested_after_eur`.
- `src/portfolio_dashboard/mcp_server/watchlist_tools.py` provides `WatchlistChangeService` (`preview_watchlist_change` / `commit_watchlist_change`, wired fail-closed via `JOURNAL_WRITES_ENABLED=1` + `PORTFOLIO_WATCHLIST_RANGE`, `WATCHLIST_WRITER_ALLOW_NEW_INSTRUMENTS` default off); retries reuse matching `PLANNED` log rows and concurrent `ALREADY_PRESENT` adds stay `PLANNED` instead of `WRITTEN`.
- `src/portfolio_dashboard/correction_plan.py` provides the pure planner `plan_correction` (reusing `booking_plan.py`, `ledger.py`, `sheet_tables.py` and `journal_writer.py`), with non-comparing `Sale.txn_id` in `ledger.py` for O(n log n) affected-sale diffs; linked transfers and missing/ambiguous side-tab rows are refused without guessing, and `Verkäufe` lookup skips unlinked `Ausbuchung` disposals (`skipped_non_sale`).
- `BookingService` exposes `preview_correction`, `list_changes` (never creates `journal_change_log.sqlite3`; tie-breaks via `ORDER BY created_at DESC, rowid DESC`), and `preview_undo` (restores exact `cells_before`, validates `col_index` against headers, refuses changed cells/formulas/non-written states); `_reserved_all_tabs_from_log` scans `cells_before` and `cells_after` so removed/undone `txn_id`s stay retired.
- `_BookingPreviewRecord.fingerprint_tabs` stores the exact tab roles hashed at preview time so `commit_booking` matches `preview_correction` and `preview_undo` even when inspected side tabs have no cell changes or preserved formulas; edits to inflows with blank `gebuehr_eur` preserve the existing row's implicit fee (`amount_eur - quantity * price_eur`) instead of silently adding `DEFAULT_BUY_FEE_EUR`.
- `LocalRequestClient.submit_booking_refresh()` shares local `full` requests marked `after_booking: true` from the inbox for 60 seconds. `backend/requests.py` dispatches them after that window using the existing poll timer and full-run limits.
- MCP `get_refresh_status` uses the shared request status interpreter. The app reloads the snapshot manifest on `done` so `get_depot` reads the published units.
- `skills/portfolio-booking/SKILL.md` lists the booking workflow's MCP tools and input fields. `tests/test_mcp_skill_e2e.py` checks the table against ASGI `tools/list`.
- `tests/test_mcp_booking_refresh.py` rehearses booking through undo on one synthetic workbook and uses the ledger from the written journal to simulate snapshot publication.
- `src/portfolio_dashboard/journal_layout.py` loads the private tab layout (`JOURNAL_LAYOUT_FILE`) into `TabPolicy` objects and resolves side tab rows, copied formulas and the `Depot` row per preview (`LayoutPlanner`). `JournalWriterConfig.has_layout` gates every layout behaviour: one typed `spreadsheets:batchUpdate`, `=DATE(y;m;d)` read as a date, date formats, and a fingerprint without formula results outside `Transaktionen`. `tests/test_journal_layout.py` holds the synthetic layout workbook, which the rehearsal in `tests/test_mcp_booking_refresh.py` reuses.
- With a tab layout, `_match_depot_rows` uses `sheet_parser._is_summary` (label plus missing `Typ`), so a benchmark row with an ISIN is no position and a holding named `Total` is one. `LayoutPlanner._last_entry_row` counts only typed-in days, or the `txn_id` in tabs without a day column.
- `journal_layout.backdated_warnings` names later sales (`later_sales_changed`) and other positions reached through a linked transfer (`other_position_cost_changed`); their rows are never rewritten by a booking.
