---
next_role: REVIEWER
current_issue: 524
current_pr: 534
integration_branch: agents/data-integrity
issues: [524, 525, 526, 527, 528, 529, 530, 531, 532]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing yet — relay initialized)

## In progress

- Issue **#524** implemented on `issue-524-target-currency`, PR **#534** open against `agents/data-integrity`.

## Next step

- Review PR **#534** (issue **#524**) as `REVIEWER`.

## Open questions / decisions taken

- Updated `tests/theme_figures.json` (`SAP.DE|16|12`, `9988.HK|16|12`) and regenerated `src/portfolio_dashboard/demo_snapshot/` (`SAP.DE`, `9988.HK`, `manifest.json`) because both fixtures include non-US listings whose topic 16 output changed intentionally (`MSFT|16|12` unchanged).

## Known pitfalls

- Never force-push `agents/data-integrity`.
- Issue PRs target `agents/data-integrity`, not the default branch; the reviewer closes issues manually after merging.
