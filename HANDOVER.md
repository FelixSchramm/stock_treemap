---
next_role: WORKER
current_issue: 682
current_pr: null
integration_branch: agents/d1-journal
issues: [483, 484, 485, 486, 682, 487, 488, 489]
---

# HANDOVER

## Done

- **#483**: journal database with versioned migrations, merged with PR #683.
- **#484**: accounts, instruments and versioned bookings (migration `0002`, `journal_db/bookings.py`), merged with PR #684.
- **#485**: watchlist, manual prices, leverage data and instruments without ISIN (migration `0003`), merged with PR #685.
- **#486**: booking checks, duplicate warning and idempotent requests (migration `0004`, `journal_db/rules.py`), merged with PR #686.

## In progress

- Nothing.

## Next step

- Implement #682 as `WORKER`: star schema views on the journal. Schema changes go into migration `0005`, views only.
