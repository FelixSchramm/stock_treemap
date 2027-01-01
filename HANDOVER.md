---
next_role: WORKER
current_issue: 485
current_pr: null
integration_branch: agents/d1-journal
issues: [483, 484, 485, 486, 682, 487, 488, 489]
---

# HANDOVER

## Done

- **#483**: journal database with versioned migrations, merged with PR #683.
- **#484**: accounts, instruments and versioned bookings (migration `0002`, `journal_db/bookings.py`), merged with PR #684.

## In progress

- Nothing.

## Next step

- Implement #485 as `WORKER`: watchlist, manual prices, leverage data and instruments without ISIN, as migration `0003`.
