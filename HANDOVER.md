---
next_role: REVIEWER
current_issue: 659
current_pr: 665
integration_branch: agents/follow-ups-2
issues: [657, 656, 634, 659]
---

# HANDOVER

## Done

- #634: PR #663 merged as `4781a6d` after the full GitHub CI run passed for `e427cca`. Issue closed.

## In progress

- #659: PR #665 (`issue-659-tab-layout-file`) is open against `agents/follow-ups-2`. Affected test files and `ruff check .` pass locally; the full suite runs on GitHub.

## Next step

- Review PR #665. Start with its `## Reviewer brief`; it lists the open doubts.

## Open questions

- Assumption: the booking writer never inserts rows in side tabs. The owner keeps blank rows above a total row and enters the first sale row by hand.
- Assumption: later sales whose FIFO cost changes through a backdated trade are named in a warning, not rewritten in the sale tab.
