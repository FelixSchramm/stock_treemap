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
