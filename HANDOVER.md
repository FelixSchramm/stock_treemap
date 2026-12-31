---
next_role: REVIEWER
current_issue: 537
current_pr: 591
integration_branch: agents/analysis-reports
issues: [537, 538, 539, 540, 541, 542, 543, 544, 545, 546, 547, 548, 549, 550, 551, 552]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- (nothing merged yet)

## In progress

- Issue **#537** — PR **#591** (`issue-537-report-contract`, ready for review).

## Next step

- Review PR **#591** for issue **#537** as `REVIEWER`.

## Open questions / decisions taken

- Note: `gh issue view 537` failed due to deprecated `projectCards`; use `gh issue view 537 --json number,title,state,labels,body,url`.

## Known pitfalls

- Never force-push `agents/analysis-reports`.
- Issue PRs target `agents/analysis-reports`, not the default branch; the reviewer closes issues manually after merging.
