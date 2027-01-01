---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/follow-ups-2
issues: [657, 656, 634, 659]
---

# HANDOVER

## Done

- #659: PR #665 merged as `223a1c1` after the full GitHub CI run passed for `5b19f84`. Issue closed.
- All issues of this run (#657, #656, #634, #659) are merged into `agents/follow-ups-2`.

## In progress

- Nothing.

## Next step

- Owner: create the private layout file on the server and enter the ISIN per position in the Depot tab before switching bookings on (`docs/MCP_SERVER.md`).

## Open questions

- Assumption: the booking writer never inserts rows in side tabs. The owner keeps blank rows above a total row and enters the first sale row by hand.
- Assumption: later sales and other positions whose cost changes through a backdated trade are named in a warning, not rewritten.
